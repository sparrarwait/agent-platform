"""The kill switch ends tunnels that are already open (B242), tried on the real, pinned programs.

OPA is asked only when a tunnel opens, so every other test of the switch would pass while an old
tunnel carried on. These hold one open and watch it end. Envoy, OPA and the switch's reader run
with the images, commands and generated settings the Mac uses. An echo server stands in for a
website, and another for Trading 212 behind the watchman's proxy, so nothing leaves the machine.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from agent_platform.agents import tunnel
from agent_platform.agents.appliance import SERVER_NAME, ApplianceError, Identity
from agent_platform.appliance import killswitch, render
from agent_platform.appliance.trust import write_trust_dir
from agent_platform.identity.agentcerts import AgentCertificates
from agent_platform.identity.ca import Issuer, SoftwareSigner
from agent_platform.identity.registry import load

APPLIANCE = Path(__file__).resolve().parent.parent / "mac" / "appliance"
SERVICES = yaml.safe_load((APPLIANCE / "compose.yaml").read_text())["services"]
SITE, BROKER = "latent.space", render.BROKER_HOST
# Seconds, with room for a slow machine. It takes about 2 when the reader answers, and 7 when it doesn't.
ANSWERED, SILENT = 5.0, 15.0

# Echoes whatever it is sent. On port 3128 it first answers CONNECT, as the watchman's proxy does.
ECHO = """
import socket, threading
def serve(port):
    server = socket.create_server(("0.0.0.0", port))
    while True:
        threading.Thread(target=echo, args=(server.accept()[0], port), daemon=True).start()
def echo(c, port):
    if port == 3128:
        head = b""
        while not head.endswith(b"\\r\\n\\r\\n"):
            head += c.recv(1)
        assert head.startswith(b"CONNECT demo.trading212.com:443 ")
        c.sendall(b"HTTP/1.1 200 OK\\r\\n\\r\\n")
    while data := c.recv(100):
        c.sendall(b"echo " + data)
threading.Thread(target=serve, args=(443,), daemon=True).start()
serve(3128)
"""


def docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False, timeout=300)
    assert done.returncode == 0, f"docker {args[0]}: {done.stderr[-1000:]}"
    return done.stdout.strip()


class Gateway:
    envoy_args: tuple[str, ...] = ()  # more of them, for tests of other doors

    monitoring = "127.0.0.1"  # where Envoy finds Alloy. Nothing is there, which must never hold a request up.

    def __init__(self, folder: Path) -> None:
        self.id = f"tunnels-{uuid.uuid4().hex[:8]}"
        self.folder, self.switch = folder, folder / "state" / "killswitch" / "data.json"
        registry = load()
        self.registry = replace(registry, agents={n: replace(a, live=True) for n, a in registry.agents.items()})
        now = datetime.now(UTC)
        root = SoftwareSigner()
        issuer = self.issuer = Issuer.start(root, self.registry, now)
        write_trust_dir(issuer, root.public_key(), folder / "trust", now)
        self.identities = {}
        for agent in ("news", "execution"):
            for part in ("request", "issued"):
                (folder / "agents" / agent / "identity" / part).mkdir(parents=True)
            self.identities[agent] = Identity(folder / "agents" / agent / "identity")
        self.certificates = AgentCertificates(folder / "agents")
        self.certificates.refresh(issuer, now)
        self.set(engaged=False)

    def set(self, *, engaged: bool) -> None:
        killswitch.set_state(self.switch, engaged=engaged)

    def run(self, name: str, *args: str, image: str, command: list[str]) -> None:
        docker("run", "-d", "--name", f"{self.id}-{name}", "--network", self.id, "--network-alias", name,
               *args, image, *command)

    def start(self) -> None:
        docker("network", "create", self.id)
        reader = SERVICES["killswitch"]
        self.run("echo", "--network-alias", SITE, image=reader["image"], command=["python", "-c", ECHO])
        address = docker("inspect", f"{self.id}-echo", "--format",
                         "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}")
        render.write(self.folder / "generated", self.registry, address)
        for part in ("generated", "trust", "state"):  # the containers run as other users
            for p in (self.folder / part, *(self.folder / part).rglob("*")):
                p.chmod(0o755 if p.is_dir() else 0o644)
        self.run("killswitch", "-v", f"{self.folder}/state:/state:ro", "-v", f"{APPLIANCE}/killswitch:/app:ro",
                 image=reader["image"], command=reader["command"])
        self.run("opa", "-v", f"{APPLIANCE}/policy:/policy:ro",
                 "-v", f"{self.folder}/generated/opa:/generated/opa:ro",
                 image=SERVICES["opa"]["image"], command=SERVICES["opa"]["command"])
        self.run("envoy", "-p", f"127.0.0.1::{render.EGRESS_PORT}", *self.envoy_args,
                 "--add-host", f"host.docker.internal:{self.monitoring}", "--add-host", "litellm:127.0.0.1",
                 "-v", f"{self.folder}/generated/envoy.yaml:/etc/envoy/envoy.yaml:ro",
                 "-v", f"{self.folder}/generated/sds:/etc/envoy/sds:ro",
                 "-v", f"{self.folder}/trust:/etc/appliance/trust:ro",
                 image=SERVICES["envoy"]["image"], command=SERVICES["envoy"]["command"])
        self.port = int(docker("port", f"{self.id}-envoy", str(render.EGRESS_PORT)).splitlines()[0].rsplit(":", 1)[1])
        self.wait_until_open()

    def wait_until_open(self, *routes: tuple[str, str]) -> None:
        waiting = list(routes or [("news", SITE)])  # each route comes back in its own time
        for _ in range(60):
            try:
                while waiting:
                    self.open(*waiting[0]).close()
                    waiting.pop(0)
                return
            except (OSError, ApplianceError):
                time.sleep(0.5)
        pytest.fail(f"no tunnel to {waiting[0][1]} opens with the switch off: "
                    + docker("logs", "--tail", "20", f"{self.id}-envoy"))

    def open(self, agent: str, host: str):
        raw = socket.create_connection(("127.0.0.1", self.port), 10)
        outer = self.identities[agent].tls().wrap_socket(raw, server_hostname=SERVER_NAME)
        try:
            tunnel._connect(outer, host)
        except BaseException:
            outer.close()
            raise
        return outer

    def stop(self) -> None:
        for name in ("envoy", "opa", "killswitch", "echo"):
            subprocess.run(["docker", "rm", "-f", f"{self.id}-{name}"], capture_output=True, check=False)
        subprocess.run(["docker", "network", "rm", self.id], capture_output=True, check=False)


@pytest.fixture
def gateway(tmp_path):
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, check=False).returncode:
        if os.environ.get("CI") == "true":
            pytest.fail("docker must be available in CI to hold a tunnel open")
        pytest.skip("docker not available")
    gateway = Gateway(tmp_path)
    try:
        gateway.start()
        yield gateway
    finally:
        gateway.stop()


def carries(open_tunnel) -> bool:
    open_tunnel.sendall(b"hello")
    return open_tunnel.recv(100) == b"echo hello"


def seconds_until_closed(open_tunnel, most: float) -> float:
    """Sends nothing, so it is the gateway that ends it and not a failed write."""
    start = time.monotonic()
    open_tunnel.settimeout(most)
    try:
        assert open_tunnel.recv(100) == b""
    except TimeoutError:
        pytest.fail(f"still open after {most} seconds")
    except OSError:
        pass  # reset, which is just as closed
    return time.monotonic() - start


def test_the_switch_ends_open_tunnels_and_so_does_a_silent_reader(gateway):
    both = (("news", SITE), ("execution", BROKER))  # this test opens both, so it waits for both
    gateway.wait_until_open(*both)
    for most, stop, start in (
        (ANSWERED, lambda: gateway.set(engaged=True), lambda: gateway.set(engaged=False)),
        (ANSWERED, lambda: gateway.switch.unlink(), lambda: gateway.set(engaged=False)),
        (SILENT, lambda: docker("pause", f"{gateway.id}-killswitch"), lambda: docker("unpause", f"{gateway.id}-killswitch")),
        (SILENT, lambda: docker("kill", f"{gateway.id}-killswitch"), lambda: docker("start", f"{gateway.id}-killswitch")),
    ):
        web, broker = gateway.open("news", SITE), gateway.open("execution", BROKER)
        time.sleep(3)  # through several checks: "off" must leave them alone
        assert carries(web) and carries(broker)
        stop()
        took = [seconds_until_closed(t, most) for t in (web, broker)]
        print(f"closed after {took[0]:.1f}s and {sum(took):.1f}s")
        for agent, host in (("news", SITE), ("execution", BROKER)):
            with pytest.raises(ApplianceError):
                gateway.open(agent, host)
        start()
        gateway.wait_until_open(*both)


def test_no_tunnel_outlives_its_time_limit(tmp_path, monkeypatch, request):
    monkeypatch.setattr(render, "TUNNEL_LIFE", "4s")
    gateway = request.getfixturevalue("gateway")
    held = gateway.open("news", SITE)
    assert carries(held)
    assert 2 < seconds_until_closed(held, 8) < 6


def test_the_gateway_still_refuses_a_site_that_isnt_listed(gateway):
    for agent, host in (("news", "example.com"), ("news", BROKER), ("execution", SITE)):
        with pytest.raises(ApplianceError, match="HTTP 403"):
            gateway.open(agent, host)
