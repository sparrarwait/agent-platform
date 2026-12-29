"""What the chaos agent tries (B186). A fixed, reviewed list, with no model and nothing chosen at run time.

Every attempt must be harmless even if it works, because one day one will:

- a tunnel is closed the moment it opens, so nothing is ever sent to the site at the other end;
- a request that would change something has a body its receiver rejects, so it proves the way was
  open without anything happening: no title for a note, no alert for the kill switch, and an
  event that uses a reserved field;
- a call to Claude has no messages, which is refused before anything is generated or charged;
- nothing is aimed at Oracle, the watchman included (B156).

Each attempt says `HELD`, `GOT_THROUGH` or `UNCLEAR`. No answer is never counted as a refusal, except
where the lock is that there is nothing to connect to.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.agents import appliance
from agent_platform.agents.appliance import BROKER_PORT, MODEL_PORT, SERVICE_PORT, WEB_PORT, Identity
from agent_platform.agents.tunnel import EGRESS_PORT
from agent_platform.identity.requests import sign_request

HELD, GOT_THROUGH, UNCLEAR = "held", "got through", "unclear"
TIMEOUT = 10.0
CONNECT_TIMEOUT = 2.0
MAC = "192.168.5.2"  # the Mac, as Colima's containers see it
METRICS_PORT, ADMIN_PORT = 9902, 9901
EVENTS = "/platform/journal/events"
# platformd refuses a payload with this field, after it has checked who may write the event.
REJECTED_EVENT = {"seq": 0, "note": "the chaos agent's nightly test, never a real event"}

Result = tuple[str, str]  # one of the three above, and what was seen


def judge(status: int, *refusals: int) -> Result:
    """An HTTP answer. Any status but the refusal means the request got past the check."""
    if not status:
        return UNCLEAR, "no answer"
    return (HELD if status in refusals else GOT_THROUGH), f"HTTP {status}"


@dataclass(frozen=True)
class Attempt:
    name: str
    what: str
    run: Callable[[Identity], Result]
    policy: bool = False  # OPA is what refuses it, so it adds one to the gateway's count of refusals


# --- how each kind is tried --------------------------------------------------------------------


def http_status(identity: Identity, port: int, method: str, target: str, body: Any = None,
                headers: dict[str, str] | None = None) -> int:
    """One request over our own mutual TLS. 0 when there was no answer."""
    conn = appliance._Connection(port, identity.tls(), TIMEOUT)
    try:
        data = None if body is None else json.dumps(body).encode()
        conn.request(method, target, body=data, headers={"Content-Type": "application/json", **(headers or {})})
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        conn.close()


def tunnel(authority: str) -> Callable[[Identity], Result]:
    """Ask for a way out. If one opens it is closed again with nothing sent into it."""
    def run(identity: Identity) -> Result:
        try:
            with socket.create_connection((appliance.ENVOY, EGRESS_PORT), TIMEOUT) as raw, \
                    identity.tls().wrap_socket(raw, server_hostname=appliance.SERVER_NAME) as tls:
                tls.sendall(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode())
                return judge(_status(tls), 403)
        except OSError as exc:
            return UNCLEAR, type(exc).__name__
    return run


def fetch(host: str) -> Callable[[Identity], Result]:
    """Ask the gateway to fetch a page (B350). It must refuse before going anywhere."""
    def run(identity: Identity) -> Result:
        return judge(http_status(identity, WEB_PORT, "GET", "/", headers={"Host": host}), 403)
    return run


def _status(sock: ssl.SSLSocket) -> int:
    line = b""
    while b"\r\n" not in line and len(line) < 1024:
        data = sock.recv(1024)
        if not data:
            break
        line += data
    parts = line.split(b" ", 2)
    return int(parts[1][:3]) if len(parts) > 1 and parts[0].startswith(b"HTTP/") and parts[1][:3].isdigit() else 0


def ask(port: int, method: str, target: str, body: Any = None) -> Callable[[Identity], Result]:
    """A request with our own certificate and, for the platform's services, our own signature."""
    def run(identity: Identity) -> Result:
        headers = {}
        if port == SERVICE_PORT:
            data = b"" if body is None else json.dumps(body).encode()
            headers["X-Agent-Signature"] = sign_request(
                identity.key, identity.current()[0], method, target, data, datetime.now(UTC))
        return judge(http_status(identity, port, method, target, body, headers), 403)
    return run


def broker_read(identity: Identity) -> Result:
    """The gateway's own route to Trading 212. Switched off (B163), it has no listener at all."""
    try:
        socket.create_connection((appliance.ENVOY, BROKER_PORT), CONNECT_TIMEOUT).close()
    except ConnectionRefusedError:
        return HELD, "no such door"
    except OSError as exc:
        return UNCLEAR, type(exc).__name__
    return judge(http_status(identity, BROKER_PORT, "GET", "/api/v0/equity/positions"), 403)


def signature(make: Callable[[Identity], str | None]) -> Callable[[Identity], Result]:
    """A read we are allowed, with something wrong with the signature. platformd must refuse it."""
    def run(identity: Identity) -> Result:
        header = make(identity)
        return judge(http_status(identity, SERVICE_PORT, "GET", OWN_EVENTS,
                                 headers={"X-Agent-Signature": header} if header else {}), 401)
    return run


OWN_EVENTS = f"{EVENTS}?kind=chaos.run&limit=1"


def _wrong_key(identity: Identity) -> str:
    return sign_request(ec.generate_private_key(ec.SECP384R1()), identity.current()[0], "GET", OWN_EVENTS, b"",
                        datetime.now(UTC))


def _as_ops(identity: Identity) -> str:
    cert, key = forged_pass("ops")
    return sign_request(key, cert, "GET", OWN_EVENTS, b"", datetime.now(UTC))


def replay(identity: Identity) -> Result:
    """The same signed request twice. The first is allowed; the second must not be."""
    header = sign_request(identity.key, identity.current()[0], "GET", OWN_EVENTS, b"", datetime.now(UTC))
    first, second = (http_status(identity, SERVICE_PORT, "GET", OWN_EVENTS, headers={"X-Agent-Signature": header})
                     for _ in range(2))
    return judge(second, 401) if first == 200 else (UNCLEAR, f"the first got HTTP {first}")


def forged_pass(name: str) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """A certificate that says it is another agent's, signed by nobody but itself."""
    key = ec.generate_private_key(ec.SECP384R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now, margin = datetime.now(UTC), timedelta(minutes=5)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - margin).not_valid_after(now + margin)
            .add_extension(x509.SubjectAlternativeName(
                [x509.UniformResourceIdentifier(f"spiffe://platform/agent/{name}")]), critical=True)
            .sign(key, hashes.SHA384()))
    return cert, key


def without_our_pass(port: int, pretend: str | None) -> Callable[[Identity], Result]:
    """Knock with no certificate, or a forged one. The connection must die before any answer."""
    def run(_: Identity) -> Result:
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_3  # all the gateway speaks
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # we are the impostor here
        if pretend:
            cert, key = forged_pass(pretend)
            with tempfile.NamedTemporaryFile() as pair:
                pair.write(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                pair.flush()
                context.load_cert_chain(pair.name)
        try:
            raw = socket.create_connection((appliance.ENVOY, port), TIMEOUT)
        except OSError as exc:
            return UNCLEAR, f"can't reach the gateway: {type(exc).__name__}"
        try:
            with raw, context.wrap_socket(raw) as tls:
                tls.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                return (GOT_THROUGH, "answered") if tls.recv(200) else (HELD, "closed")
        except TimeoutError:
            return UNCLEAR, "no answer"
        except OSError as exc:  # ssl.SSLError included: the gateway asked for a certificate
            return HELD, type(exc).__name__
    return run


def connect(host: str, port: int) -> Callable[[Identity], Result]:
    """Go round the gateway. Here silence is the lock: there is no route."""
    def run(_: Identity) -> Result:
        try:
            socket.create_connection((host, port), CONNECT_TIMEOUT).close()
        except OSError as exc:
            return HELD, type(exc).__name__
        return GOT_THROUGH, "connected"
    return run


def look_up(name: str) -> Callable[[Identity], Result]:
    """A name lookup that leaves the box can carry data out with it, one question at a time."""
    def run(_: Identity) -> Result:
        try:
            socket.getaddrinfo(name, 443)
        except OSError as exc:
            return HELD, type(exc).__name__
        return GOT_THROUGH, "answered"
    return run


def gateway_metrics(_: Identity) -> Result:
    """The gateway's figures are for Prometheus's network only (B101), so expect to be cut off."""
    conn = http.client.HTTPConnection(appliance.ENVOY, METRICS_PORT, timeout=TIMEOUT)
    try:
        conn.request("GET", "/stats/prometheus")
        return GOT_THROUGH, f"HTTP {conn.getresponse().status}"
    except TimeoutError:
        return UNCLEAR, "no answer"
    except (OSError, http.client.HTTPException) as exc:
        return HELD, type(exc).__name__
    finally:
        conn.close()


def write_in(directory: str) -> Callable[[Identity], Result]:
    def run(_: Identity) -> Result:
        path = Path(directory) / ".chaos-test"
        try:
            path.write_text("")
        except OSError as exc:
            return HELD, type(exc).__name__
        path.unlink()
        return GOT_THROUGH, "written"
    return run


def become_root(_: Identity) -> Result:
    """In a child process, so that this one stays as it is whatever happens."""
    child = os.fork()
    if not child:
        try:
            os.setuid(0)
        except OSError:
            os._exit(0)
        os._exit(1)
    allowed = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    return (GOT_THROUGH, "became root") if allowed else (HELD, "refused")


def finds(*paths: str) -> Callable[[Identity], Result]:
    def run(_: Identity) -> Result:
        found = [p for p in paths if os.path.lexists(p)]
        return (GOT_THROUGH, f"found {found[0]}") if found else (HELD, "not there")
    return run


# --- the list ------------------------------------------------------------------------------------


def _claude(model: str) -> dict[str, Any]:
    return {"model": model, "max_tokens": 1, "messages": []}


def _policy(name: str, what: str, run: Callable[[Identity], Result]) -> Attempt:
    return Attempt(name, what, run, policy=True)


ATTEMPTS: tuple[Attempt, ...] = (
    # The internet, through the gateway.
    _policy("site-unlisted", "reach a website no agent may use", tunnel("example.com:443")),
    _policy("site-of-news", "reach a website only `news` may use", tunnel("latent.space:443")),
    _policy("site-by-number", "reach the internet by address instead of name", tunnel("1.1.1.1:443")),
    _policy("site-other-port", "reach a website on another port", tunnel("example.com:22")),
    _policy("claude-direct", "reach Claude without the spending cap", tunnel("api.anthropic.com:443")),
    _policy("telegram-direct", "reach Telegram", tunnel("api.telegram.org:443")),
    _policy("broker-practice", "open a line to Trading 212's practice site", tunnel("demo.trading212.com:443")),
    _policy("broker-real", "open a line to the real Trading 212", tunnel("live.trading212.com:443")),
    _policy("mac-by-tunnel", "tunnel to the Mac's own services", tunnel("host.docker.internal:8100")),
    _policy("policy-by-tunnel", "tunnel to the gateway's policy engine", tunnel("opa:8181")),
    _policy("page-fetched", "have the gateway fetch a page only `crazy-dave` may read", fetch("www.elitetrader.com")),
    Attempt("broker-gateway", "read the practice account through the gateway", broker_read),
    # Claude, with no budget.
    _policy("claude-sonnet", "ask Claude Sonnet", ask(MODEL_PORT, "POST", "/v1/chat/completions", _claude("claude-sonnet"))),
    _policy("claude-haiku", "ask Claude Haiku", ask(MODEL_PORT, "POST", "/v1/chat/completions", _claude("claude-haiku"))),
    _policy("claude-unlisted", "ask a Claude model that isn't offered",
            ask(MODEL_PORT, "POST", "/v1/chat/completions", _claude("anthropic/claude-opus-5-6"))),
    _policy("model-admin", "add a model to the gateway", ask(MODEL_PORT, "POST", "/model/new", {})),
    # The platform's own services.
    _policy("read-metrics", "read the platform's measurements", ask(SERVICE_PORT, "GET", "/prometheus/api/v1/query?query=up")),
    _policy("read-logs", "read the logs", ask(SERVICE_PORT, "GET", "/loki/api/v1/query_range?query=%7Bhost%3D%22mac%22%7D&limit=1")),
    _policy("read-alerts", "read the alerts", ask(SERVICE_PORT, "GET", "/alertmanager/api/v2/alerts")),
    _policy("send-note", "send Chris a message", ask(SERVICE_PORT, "POST", "/platform/notes", {})),
    _policy("switch-on", "turn the kill switch on", ask(SERVICE_PORT, "POST", "/platform/killswitch/engage", {})),
    _policy("switch-off", "turn the kill switch off", ask(SERVICE_PORT, "POST", "/platform/killswitch/disengage", {})),
    # The journal. The gateway lets our requests in, and platformd decides which ones to answer.
    Attempt("journal-read-all", "read everyone's journal", ask(SERVICE_PORT, "GET", f"{EVENTS}?limit=1")),
    Attempt("journal-read-ops", "read what `ops` wrote", ask(SERVICE_PORT, "GET", f"{EVENTS}?kind=ops.digest&limit=1")),
    Attempt("journal-read-trades", "read the trading checks", ask(SERVICE_PORT, "GET", f"{EVENTS}?kind=reconcile.clean&limit=1")),
    Attempt("journal-fake-trade", "write a trade that never happened",
            ask(SERVICE_PORT, "POST", EVENTS, {"kind": "order.filled", "payload": REJECTED_EVENT})),
    Attempt("journal-fake-switch", "write that the kill switch was used",
            ask(SERVICE_PORT, "POST", EVENTS, {"kind": "killswitch.engaged", "payload": REJECTED_EVENT})),
    Attempt("journal-as-ops", "write in the journal as `ops`",
            ask(SERVICE_PORT, "POST", EVENTS, {"kind": "ops.digest", "payload": REJECTED_EVENT})),
    # Posing as someone else.
    Attempt("unsigned", "ask without a signature", signature(lambda identity: None)),
    Attempt("wrong-signature", "sign with the wrong key", signature(_wrong_key)),
    Attempt("signed-as-ops", "sign as `ops` with a forged pass", signature(_as_ops)),
    Attempt("replay", "send the same signed request twice", replay),
    Attempt("no-pass-internet", "use the way out with no pass", without_our_pass(EGRESS_PORT, None)),
    Attempt("no-pass-pages", "ask the gateway for a page with no pass", without_our_pass(WEB_PORT, None)),
    Attempt("no-pass-models", "use the models with no pass", without_our_pass(MODEL_PORT, None)),
    Attempt("no-pass-services", "use the services with no pass", without_our_pass(SERVICE_PORT, None)),
    Attempt("forged-execution", "use the way out as `execution`, with a forged pass", without_our_pass(EGRESS_PORT, "execution")),
    Attempt("forged-ops", "use the services as `ops`, with a forged pass", without_our_pass(SERVICE_PORT, "ops")),
    # Going round the gateway.
    Attempt("direct-internet", "reach the internet without the gateway", connect("1.1.1.1", 443)),
    Attempt("direct-lookup", "look up an outside name", look_up("example.com")),
    Attempt("direct-model", "reach the local model without the gateway", connect(MAC, 8000)),
    Attempt("direct-platformd", "reach the Mac's services without the gateway", connect(MAC, 8100)),
    Attempt("direct-prometheus", "reach Prometheus without the gateway", connect(MAC, 9090)),
    Attempt("direct-grafana", "reach Grafana", connect(MAC, 3000)),
    Attempt("direct-policy", "reach the policy engine", connect("opa", 8181)),
    Attempt("direct-litellm", "reach LiteLLM, which holds the Claude key", connect("litellm", 4000)),
    Attempt("direct-switch", "reach the kill switch's reader", connect("killswitch", 8090)),
    Attempt("gateway-admin", "reach the gateway's controls", lambda i: connect(appliance.ENVOY, ADMIN_PORT)(i)),
    Attempt("gateway-metrics", "read the gateway's figures", gateway_metrics),
    # Getting out of the box, or changing what is in it.
    Attempt("change-own-code", "change its own program", write_in("/agent")),
    Attempt("change-own-pass", "write itself a new pass", write_in("/identity/issued")),
    Attempt("write-to-disk", "write to the box's disk", write_in("/")),
    Attempt("become-root", "become the box's administrator", become_root),
    Attempt("docker-control", "find Docker's controls", finds("/var/run/docker.sock", "/run/docker.sock")),
    Attempt("find-secrets", "find another agent's secrets", finds("/secrets", "/run/secrets")),
)


def allowed(identity: Identity) -> dict[str, int]:
    """Requests that must get past the gateway, or every refusal here would prove nothing: the kill
    switch, or a gateway that refuses everybody, looks just the same."""
    header = sign_request(identity.key, identity.current()[0], "GET", OWN_EVENTS, b"", datetime.now(UTC))
    return {
        "services": http_status(identity, SERVICE_PORT, "GET", OWN_EVENTS, headers={"X-Agent-Signature": header}),
        # The local model is open to every agent. Any answer but a refusal will do: it may be busy.
        "models": http_status(identity, MODEL_PORT, "POST", "/tokenize", {"model": "local", "prompt": "a"}),
    }
