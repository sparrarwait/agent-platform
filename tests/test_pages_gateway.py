"""The Mac's own pages behind the real, pinned Envoy (B240): a browser on this Mac gets in, an agent
doesn't, and the service has no way out. Nothing here leaves the machine."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from agent_platform.appliance import render
from agent_platform.identity.registry import load
from agent_platform.pages import DIGEST_PORT, HOME_PORT, ROADMAP_PORT, signin
from agent_platform.pages.grouping import grouped

ROOT = Path(__file__).resolve().parent.parent
ENVOY = yaml.safe_load((ROOT / "mac/appliance/compose.yaml").read_text())["services"]["envoy"]
PAGES = yaml.safe_load((ROOT / "mac/pages/compose.yaml").read_text())["services"]["pages"]
LOCKED = ["--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true"]
PASSWORD = "correct horse battery"

# What a break-in to a container could try: each of these should end without an answer.
TRY = """
import socket, sys
for host, port in (a.rsplit(":", 1) for a in sys.argv[1:]):
    try:
        s = socket.create_connection((host, int(port)), 3)
        s.sendall(f"GET / HTTP/1.1\\r\\nHost: localhost:{port}\\r\\n\\r\\n".encode())
        s.settimeout(3)
        print(host, port, "ANSWERED" if s.recv(10) else "nothing")
    except OSError:
        print(host, port, "nothing")
"""


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False, timeout=300)
    assert done.returncode == 0 or not check, done.stderr[-2000:]
    return done.stdout.strip()


@pytest.fixture(scope="module")
def gateway(tmp_path_factory):
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, check=False).returncode:
        if os.environ.get("CI"):
            pytest.fail("docker must be available in CI")
        pytest.skip("docker not available")
    tmp, tag = tmp_path_factory.mktemp("pages"), f"pages-test-{uuid.uuid4().hex[:8]}"
    render.write(tmp / "generated", load(), "10.20.1.10")
    for folder in ("trust", "broker", "runtime/lib/agent_platform", "runtime/site", "sign-in", "state", "digest", "analyses"):
        (tmp / folder).mkdir(parents=True)
    lib = tmp / "runtime/lib/agent_platform"  # as mac/ansible/roles/pages copies it
    shutil.copy(ROOT / "src/agent_platform/__init__.py", lib)
    shutil.copytree(ROOT / "src/agent_platform/pages", lib / "pages", ignore=shutil.ignore_patterns("__pycache__"))
    for part, listed in zip(("items", "epics"), grouped(ROOT), strict=True):
        (tmp / f"runtime/{part}.json").write_text(json.dumps(listed))
    (tmp / "runtime/learning.json").write_text(json.dumps({"pages": {"map": "The map"}, "ideas": [], "questions": []}))
    for name in ("home", "learning"):
        (tmp / f"runtime/site/{name}.html").write_text(f"<p>{name}</p>")
    (tmp / "sign-in/password.json").write_text(signin.make(PASSWORD))
    for path in tmp.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    (tmp / "state").chmod(0o777)
    tmp.chmod(0o755)
    nets = {"egress": ["--subnet", render.EGRESS_SUBNET], "agents": ["--internal"], "pages": ["--internal"]}
    names = {n: f"{tag}-{n}" for n in (*nets, "envoy", "service")}
    try:
        for net, extra in nets.items():
            docker("network", "create", *extra, names[net])
        docker("run", "-d", "--name", names["service"], "--network", names["pages"], "--network-alias", "pages", *LOCKED,
               "--user", "65534", "--memory", PAGES["mem_limit"], "--memory-swap", PAGES["mem_limit"], "--pids-limit", str(PAGES["pids_limit"]),
               *(a for k, v in PAGES["environment"].items() for a in ("-e", f"{k}={v}")), "-w", "/pages", "-v", f"{tmp}/runtime:/pages:ro",
               "-v", f"{tmp}/sign-in:/sign-in:ro", "-v", f"{tmp}/state:/state", "-v", f"{tmp}/digest:/digest:ro",
               "-v", f"{tmp}/analyses:/analyses:ro", PAGES["image"], *PAGES["command"])
        docker("create", "--name", names["envoy"], "--network", names["egress"], *LOCKED,
               "--add-host", "host.docker.internal:host-gateway",
               "-p", f"127.0.0.1::{ROADMAP_PORT}", "-p", f"127.0.0.1::{HOME_PORT}", "-p", f"127.0.0.1::{DIGEST_PORT}",
               "-v", f"{tmp}/generated/envoy.yaml:/etc/envoy/envoy.yaml:ro", "-v", f"{tmp}/generated/sds:/etc/envoy/sds:ro",
               "-v", f"{tmp}/trust:/etc/appliance/trust:ro", "-v", f"{tmp}/broker:/etc/envoy/broker:ro",
               ENVOY["image"], *ENVOY["command"])
        for net in ("agents", "pages"):
            docker("network", "connect", "--alias", "envoy", names[net], names["envoy"])
        docker("start", names["envoy"])
        names["ports"] = {p: int(docker("port", names["envoy"], str(p)).splitlines()[0].rsplit(":", 1)[1]) for p in (ROADMAP_PORT, HOME_PORT, DIGEST_PORT)}
        for _ in range(60):
            try:
                if ask(names, HOME_PORT, "GET", "/")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            pytest.fail(docker("logs", names["envoy"], check=False) + docker("logs", names["service"], check=False))
        names["state"] = tmp / "state"
        yield names
    finally:
        docker("rm", "-f", names["envoy"], names["service"], check=False)
        for net in nets:
            docker("network", "rm", names[net], check=False)


def ask(gateway, port, method, path, body=None, host=None, **headers):
    c = http.client.HTTPConnection("127.0.0.1", gateway["ports"][port], timeout=30)
    if body is not None:
        headers |= {"Origin": f"http://localhost:{port}", "Content-Type": "application/json"}
    c.request(method, path, None if body is None else json.dumps(body), {"Host": host or f"localhost:{port}", **headers})
    r = c.getresponse()
    text = r.read().decode()
    c.close()
    return r.status, text, r.getheader("Set-Cookie")


def test_a_browser_on_this_mac_can_use_every_door(gateway):
    assert ask(gateway, HOME_PORT, "GET", "/")[1] == "<p>home</p>"
    assert ask(gateway, HOME_PORT, "GET", "/learning")[1] == "<p>learning</p>"
    assert "roadmap.js" in ask(gateway, ROADMAP_PORT, "GET", "/")[1]
    assert ask(gateway, ROADMAP_PORT, "GET", "/api/roadmap")[0] == 401
    status, _, cookie = ask(gateway, ROADMAP_PORT, "POST", "/api/sign-in", {"password": PASSWORD})
    assert status == 200
    session = {"Cookie": cookie.split(";")[0]}
    seen = json.loads(ask(gateway, ROADMAP_PORT, "GET", "/api/roadmap", **session)[1])
    order = {"do": "note", "rev": seen["rev"], "on": None, "kind": "thought", "verdict": None, "text": "Kept"}
    assert ask(gateway, ROADMAP_PORT, "POST", "/api/change", order, **session)[0] == 200
    assert "Kept" in docker("exec", gateway["service"], "cat", "/state/roadmap.json")
    assert ask(gateway, DIGEST_PORT, "GET", "/api/digest", **session)[0] == 401, "the roadmap's session is no use here"
    status, _, cookie = ask(gateway, DIGEST_PORT, "POST", "/api/sign-in", {"password": PASSWORD})
    assert json.loads(ask(gateway, DIGEST_PORT, "GET", "/api/digest", Cookie=cookie.split(";")[0])[1])["editions"] == []


def test_many_tries_at_once_do_not_run_it_out_of_memory(gateway):
    with ThreadPoolExecutor(8) as many:
        said = list(many.map(lambda n: ask(gateway, (ROADMAP_PORT, DIGEST_PORT)[n % 2], "POST", "/api/sign-in", {"password": PASSWORD})[0], range(24)))
    assert set(said) == {200}
    assert docker("inspect", gateway["service"], "--format", "{{.State.OOMKilled}} {{.State.Running}}") == "false true"


def test_envoy_passes_on_nothing_but_the_listed_requests(gateway):
    assert ask(gateway, HOME_PORT, "GET", "/", host="evil.example")[0] == 404
    assert ask(gateway, HOME_PORT, "POST", "/", {})[0] == 404
    assert ask(gateway, HOME_PORT, "GET", "/api/roadmap")[0] == 404
    assert ask(gateway, ROADMAP_PORT, "GET", "/learning")[0] == 404
    assert ask(gateway, ROADMAP_PORT, "DELETE", "/api/change")[0] == 404


def test_nothing_on_another_network_gets_in(gateway):
    where = [f"envoy:{p}" for p in (ROADMAP_PORT, HOME_PORT, DIGEST_PORT)]
    for net in ("agents", "pages"):
        out = docker("run", "--rm", "--network", gateway[net], PAGES["image"], "python", "-c", TRY, *where)
        assert out.splitlines() == [f"{w.replace(':', ' ')} nothing" for w in where], net
    # Nor another container on the gateway's own way out, which is where LiteLLM is.
    envoy = docker("inspect", gateway["envoy"], "--format", f'{{{{(index .NetworkSettings.Networks "{gateway["egress"]}").IPAddress}}}}')
    out = docker("run", "--rm", "--network", gateway["egress"], PAGES["image"], "python", "-c", TRY, *(w.replace("envoy", envoy) for w in where))
    assert "ANSWERED" not in out and out.count("nothing") == 3


def test_the_service_has_no_way_out_and_can_write_only_its_own_folder(gateway):
    out = docker("exec", gateway["service"], "python", "-c", TRY, "1.1.1.1:443", "example.com:80", "192.168.5.2:8000",
                 "envoy:10000", "envoy:10001", "envoy:10002", f"envoy:{render.METRICS_PORT}")
    assert "ANSWERED" not in out and out.count("nothing") == 7
    write = "import sys\nfor p in ('/pages/x', '/sign-in/x', '/digest/x', '/analyses/x', '/x', '/tmp/x'):\n try: open(p, 'w'); print('WROTE', p)\n except OSError: print('no')"
    assert docker("exec", gateway["service"], "python", "-c", write).split() == ["no"] * 6
    assert docker("inspect", gateway["service"], "--format", "{{.State.OOMKilled}} {{.RestartCount}}") == "false 0"
