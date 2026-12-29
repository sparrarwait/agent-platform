"""Pages the gateway fetches (B350), tried on the real, pinned Envoy and OPA.

A stand-in website answers on port 443 with a certificate from a made-up public authority, which
is put where Envoy looks for the real ones. It answers with what reached it, so the test sees
exactly what left the gateway. Nothing leaves the machine.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from test_open_tunnels import SERVICES, Gateway, docker

from agent_platform.agents import appliance, tunnel, web
from agent_platform.agents.appliance import ApplianceError
from agent_platform.appliance import render

SITE = "www.elitetrader.com"  # crazy-dave's
WRONG = "hn.algolia.com"  # also crazy-dave's: here its certificate is for another name
INWARD = "feeds.feedburner.com"  # also crazy-dave's: here its name points at a private address
# The stand-in site needs an address that looks public. This block is set aside for examples.
PUBLIC_SUBNET, PRIVATE_SUBNET = "203.0.113.0/24", "10.231.77.0/24"
MIXED = "export.arxiv.org"  # also crazy-dave's: a dead public address first, then the private one
NOBODY, PRIVATE_SITE = "203.0.113.200", "10.231.77.10"  # nothing there, and the private site

SERVE = """
import http.server, json, ssl
class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/moved":
            self.send_response(301); self.send_header("Location", "https://example.com/"); self.end_headers(); return
        body = json.dumps({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}}).encode()
        self.send_response(403 if self.path == "/forbidden" else 200)
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
class Counted(http.server.ThreadingHTTPServer):
    def get_request(self):
        print("connection", flush=True)
        return super().get_request()
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/site/pair.pem")
server = Counted(("0.0.0.0", 443), Site)
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
"""


def authority(folder: Path) -> None:
    """A CA, and one certificate from it for every name under elitetrader.com only."""
    now, day = datetime.now(UTC), timedelta(days=1)

    def build(subject: str, issuer: str, key, signer, *extensions) -> x509.Certificate:
        named = lambda n: x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, n)])  # noqa: E731
        builder = (x509.CertificateBuilder().subject_name(named(subject)).issuer_name(named(issuer))
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - day).not_valid_after(now + day))
        for extension in extensions:
            builder = builder.add_extension(extension, critical=False)
        return builder.sign(signer, hashes.SHA256())

    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca = build("test ca", "test ca", ca_key, ca_key, x509.BasicConstraints(ca=True, path_length=None), ski)
    cert = build("site", "test ca", key, ca_key,
                 x509.SubjectAlternativeName([x509.DNSName("*.elitetrader.com"), x509.DNSName(INWARD), x509.DNSName(MIXED)]),
                 x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski))
    pem = serialization.Encoding.PEM
    (folder / "ca.pem").write_bytes(ca.public_bytes(pem))
    (folder / "pair.pem").write_bytes(cert.public_bytes(pem) + key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    for path in folder.iterdir():
        path.chmod(0o644)


class WebGateway(Gateway):
    def start(self) -> None:
        site = self.folder / "site"
        site.mkdir()
        authority(site)
        site.chmod(0o755)
        self.envoy_args = ("-p", f"127.0.0.1::{render.WEB_PORT}",
                           "-v", f"{site}/ca.pem:/etc/ssl/certs/ca-certificates.crt:ro")
        # The site first, so that its names resolve when Envoy first looks.
        docker("network", "create", "--subnet", PUBLIC_SUBNET, f"{self.id}-site")
        docker("network", "create", "--subnet", PRIVATE_SUBNET, f"{self.id}-inside")
        docker("run", "-d", "--name", f"{self.id}-inward", "--network", f"{self.id}-inside",
               "--network-alias", INWARD, "--ip", PRIVATE_SITE, "-v", f"{site}:/site:ro",
               SERVICES["killswitch"]["image"], "python", "-c", SERVE)
        docker("run", "-d", "--name", f"{self.id}-site", "--network", f"{self.id}-site",
               "--network-alias", SITE, "--network-alias", WRONG, "-v", f"{site}:/site:ro",
               SERVICES["killswitch"]["image"], "python", "-c", SERVE)
        self.envoy_args += ("--add-host", f"{MIXED}:{NOBODY}", "--add-host", f"{MIXED}:{PRIVATE_SITE}")
        super().start()
        docker("network", "connect", f"{self.id}-site", f"{self.id}-envoy")
        docker("network", "connect", f"{self.id}-inside", f"{self.id}-envoy")
        self.web_port = int(docker("port", f"{self.id}-envoy", str(render.WEB_PORT)).splitlines()[0].rsplit(":", 1)[1])

    def stop(self) -> None:
        docker("rm", "-f", f"{self.id}-site", f"{self.id}-inward")
        super().stop()
        docker("network", "rm", f"{self.id}-site", f"{self.id}-inside")

    def identity(self, agent: str):
        if agent not in self.identities:
            now = datetime.now(UTC)
            for part in ("request", "issued"):
                (self.folder / "agents" / agent / "identity" / part).mkdir(parents=True)
            self.identities[agent] = appliance.Identity(self.folder / "agents" / agent / "identity")
            self.certificates.refresh(self.issuer, now)
        return self.identities[agent]


def wait_for_the_site(gateway) -> None:
    for _ in range(60):  # Envoy looks the name up again every few seconds
        if fetch(gateway)[0] == 200:
            return
        time.sleep(0.5)
    pytest.fail("no page arrives: " + docker("logs", "--tail", "20", f"{gateway.id}-envoy"))


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, check=False).returncode:
        if os.environ.get("CI") == "true":
            pytest.fail("docker must be available in CI to fetch a page")
        pytest.skip("docker not available")
    monkeypatch.setattr(appliance, "ENVOY", "127.0.0.1")
    gateway = WebGateway(tmp_path)
    try:
        gateway.start()
        connect = appliance._Connection.__init__
        monkeypatch.setattr(appliance._Connection, "__init__", lambda self, port, context, timeout: connect(
            self, gateway.web_port, context, timeout))
        wait_for_the_site(gateway)
        yield gateway
    finally:
        gateway.stop()


def fetch(gateway, path: str = "/", host: str = SITE, agent: str = "crazy-dave", headers=None, method: str = "GET"):
    conn = appliance._Connection(render.WEB_PORT, gateway.identity(agent).tls(), 30)
    try:
        conn.request(method, path, headers={"Host": host, **(headers or {})})
        response = conn.getresponse()
        return response.status, response.read(), response.getheader("x-gateway")
    finally:
        conn.close()


def test_the_gateway_fetches_listed_pages_and_nothing_else(gateway):
    # A listed page arrives, and only the address and what the gateway itself set reached the site.
    status, body = appliance.web_request(gateway.identity("crazy-dave"), SITE, "/et/forums?page=2")
    seen = json.loads(body)
    assert (status, seen["path"]) == (200, "/et/forums?page=2")
    assert seen["headers"] == {"host": SITE, "user-agent": render.WEB_USER_AGENT, "accept-encoding": "identity"}

    # The site's own answers come back as they are, and a redirect isn't followed.
    assert appliance.web_request(gateway.identity("crazy-dave"), SITE, "/forbidden")[0] == 403
    assert appliance.web_request(gateway.identity("crazy-dave"), SITE, "/moved")[0] == 301

    refused = (403, "refused")
    for given in (
        {"host": "example.com"},  # not listed
        {"host": "latent.space"},  # another agent's site
        {"agent": "news", "host": "latent.space"},  # an agent that still uses tunnels
        {"headers": {"Authorization": "Bearer x"}},
        {"headers": {"Cookie": "a=b"}},
        {"headers": {"X-Anything": "data"}},
        {"headers": {"Content-Length": "4"}},
        {"path": "/" + "a" * 2048},
    ):
        status, _, mark = fetch(gateway, **given)
        assert (status, mark) == refused, given
    status, _, mark = fetch(gateway, method="POST")
    assert (status, mark) == refused
    # Each of them was OPA's refusal, so it is logged and counted like any other.
    time.sleep(1)
    log = subprocess.run(["docker", "logs", f"{gateway.id}-opa"], capture_output=True, text=True, check=True)
    decisions = [json.loads(line) for line in (log.stdout + log.stderr).splitlines() if '"decision_id"' in line]
    assert sum(d.get("result") is False for d in decisions) >= 9

    # A body is refused however it is framed, including one whose length is not announced.
    for body in ([b"data"], []):
        conn = appliance._Connection(render.WEB_PORT, gateway.identity("crazy-dave").tls(), 30)
        try:
            conn.request("GET", "/", body=iter(body), headers={"Host": SITE, "Transfer-Encoding": "chunked"},
                         encode_chunked=True)
            assert conn.getresponse().status == 403, body
        finally:
            conn.close()

    # A header the gateway lets through carries nothing of the agent's: its value is replaced.
    status, body, _ = fetch(gateway, headers={"Accept-Encoding": "anything-at-all"})
    assert (status, json.loads(body)["headers"]["accept-encoding"]) == (200, "identity")

    # A certificate for another name is not accepted, though the authority is trusted.
    status, _, mark = fetch(gateway, host=WRONG)
    assert (status, mark) == (503, "refused")

    # A listed name that points inwards gets no connection, though its certificate would pass.
    status, _, mark = fetch(gateway, host=INWARD)
    assert (status, mark) == (503, "refused")  # no address is left to connect to
    # Nor when the inside address is only the second answer, for when the first doesn't connect.
    assert fetch(gateway, host=MIXED)[0] == 503
    assert "connection" not in docker("logs", f"{gateway.id}-inward")
    assert "connection" in docker("logs", f"{gateway.id}-site")

    # An agent whose pages are fetched opens no tunnel, so there is no way round.
    with pytest.raises(ApplianceError, match="HTTP 403"):
        outer = gateway.identity("crazy-dave").tls().wrap_socket(
            socket.create_connection(("127.0.0.1", gateway.port), 10), server_hostname=appliance.SERVER_NAME)
        with outer:
            tunnel._connect(outer, SITE)

    gateway.set(engaged=True)
    with pytest.raises(ApplianceError, match="HTTP 403"):
        web.Site(gateway.identity("crazy-dave"), [SITE], sleep=lambda _: None, fetched=True).get(f"https://{SITE}/")


def test_one_agent_can_ask_for_only_so_many_pages(gateway):
    time.sleep(1)  # waiting for the site used a few of this minute's pages
    answers = [fetch(gateway)[0] for _ in range(render.WEB_PER_MINUTE + 5)]
    assert answers.count(429) >= 4 and answers[:20] == [200] * 20
