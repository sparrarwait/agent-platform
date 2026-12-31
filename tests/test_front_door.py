"""The one sign-in's door (B365), behind the real, pinned Envoy and Authelia: nothing is shown
without both a sign-in and the sign-in service. Nothing here leaves the machine."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
import yaml

from agent_platform.appliance import render
from agent_platform.identity.registry import load
from agent_platform.pages import FRONT_DOOR_PORT, front_door

ROOT = Path(__file__).resolve().parent.parent
ENVOY = yaml.safe_load((ROOT / "mac/appliance/compose.yaml").read_text())["services"]["envoy"]
AUTHELIA = yaml.safe_load((ROOT / "mac/front-door/compose.yaml").read_text())["services"]["authelia"]
ADDRESS = "hub.tail0000.ts.net"
PASSWORD = "correct horse battery"
LOCKED = ["--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true"]


def test_only_the_hash_is_kept_and_the_keys_stay_the_same(tmp_path):
    front_door.write(tmp_path, ADDRESS, PASSWORD)
    first = {p.name: p.read_text() for p in (tmp_path / "secrets").iterdir()}
    front_door.write(tmp_path, ADDRESS, "another long password")
    second = {p.name: p.read_text() for p in (tmp_path / "secrets").iterdir()}
    assert PASSWORD not in str(first) and first.pop("users.yml") != second.pop("users.yml") and first == second
    assert all((tmp_path / "secrets" / name).stat().st_mode & 0o077 == 0 for name in (*first, "users.yml"))
    for address, password in (("example.com", PASSWORD), (ADDRESS, "short")):
        with pytest.raises(ValueError):
            front_door.write(tmp_path, address, password)


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False, timeout=300)
    assert done.returncode == 0 or not check, done.stderr[-2000:]
    return done.stdout.strip()


def test_there_is_no_door_until_the_address_is_set():
    names = [x["name"] for x in render.envoy_config(load(), "10.20.1.10")["static_resources"]["listeners"]]
    assert "front_door" not in names
    for wrong in ("example.com", "hub.ts.net", "a.b.ts.net/x", "*.tail0000.ts.net"):
        with pytest.raises(ValueError):
            render.envoy_config(load(), "10.20.1.10", wrong)


@pytest.fixture(scope="module")
def door(tmp_path_factory):
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, check=False).returncode:
        if os.environ.get("CI"):
            pytest.fail("docker must be available in CI")
        pytest.skip("docker not available")
    tmp, tag = tmp_path_factory.mktemp("front"), f"front-test-{uuid.uuid4().hex[:8]}"
    render.write(tmp / "generated", load(), "10.20.1.10", ADDRESS)
    for folder in ("trust", "broker", "state"):
        (tmp / folder).mkdir()
    front_door.write(tmp, ADDRESS, PASSWORD)  # as the Mac's setup writes it
    for path in tmp.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    (tmp / "state").chmod(0o777)
    tmp.chmod(0o755)
    nets = {"egress": ["--subnet", render.EGRESS_SUBNET], "front": ["--internal"]}
    names = {n: f"{tag}-{n}" for n in (*nets, "envoy", "authelia")}
    try:
        for net, extra in nets.items():
            docker("network", "create", *extra, names[net])
        env = {**AUTHELIA["environment"], "APP_ADDRESS": ADDRESS}
        docker("run", "-d", "--name", names["authelia"], "--network", names["front"], "--network-alias", "authelia", *LOCKED,
               "--user", "65534", "--memory", AUTHELIA["mem_limit"], "--pids-limit", str(AUTHELIA["pids_limit"]), "--entrypoint", "",
               *(a for k, v in env.items() for a in ("-e", f"{k}={v}")),
               "-v", f"{ROOT}/mac/front-door/configuration.yml:/config/configuration.yml:ro",
               "-v", f"{tmp}/secrets:/secrets:ro", "-v", f"{tmp}/state:/state", AUTHELIA["image"], *AUTHELIA["command"])
        docker("create", "--name", names["envoy"], "--network", names["egress"], *LOCKED,
               "--add-host", "host.docker.internal:host-gateway", "-p", f"127.0.0.1::{FRONT_DOOR_PORT}",
               "-v", f"{tmp}/generated/envoy.yaml:/etc/envoy/envoy.yaml:ro", "-v", f"{tmp}/generated/sds:/etc/envoy/sds:ro",
               "-v", f"{tmp}/trust:/etc/appliance/trust:ro", "-v", f"{tmp}/broker:/etc/envoy/broker:ro",
               ENVOY["image"], *ENVOY["command"])
        docker("network", "connect", "--alias", "envoy", names["front"], names["envoy"])
        docker("start", names["envoy"])
        names["port"] = int(docker("port", names["envoy"], str(FRONT_DOOR_PORT)).splitlines()[0].rsplit(":", 1)[1])
        for _ in range(60):
            try:
                if ask(names, "GET", "/authelia/api/health")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            pytest.fail(docker("logs", names["envoy"], check=False) + docker("logs", names["authelia"], check=False))
        yield names
    finally:
        docker("rm", "-f", names["envoy"], names["authelia"], check=False)
        for net in nets:
            docker("network", "rm", names[net], check=False)


def ask(door, method, path, body=None, host=ADDRESS, **headers):
    """As `tailscale serve` passes a browser on: the address's name, and that it came over HTTPS."""
    connection = http.client.HTTPConnection("127.0.0.1", door["port"], timeout=20)
    try:
        connection.request(method, path, body=json.dumps(body) if body else None,
                           headers={"Host": host, "X-Forwarded-Proto": "https", "Content-Type": "application/json", **headers})
        reply = connection.getresponse()
        return reply.status, dict((k.lower(), v) for k, v in reply.getheaders()), reply.read().decode()
    finally:
        connection.close()


def test_a_stranger_is_sent_to_the_sign_in(door):
    status, headers, _ = ask(door, "GET", "/", Accept="text/html")
    assert status == 302 and headers["location"].startswith(f"https://{ADDRESS}/authelia/")


def test_the_password_alone_is_not_enough(door):
    status, headers, body = ask(door, "POST", "/authelia/api/firstfactor",
                                {"username": "owner", "password": PASSWORD, "keepMeLoggedIn": False})
    assert status == 200 and json.loads(body)["status"] == "OK"
    cookie = headers["set-cookie"].split(";")[0]
    assert {"secure", "httponly"} <= {part.strip().lower() for part in headers["set-cookie"].split(";")}
    assert ask(door, "GET", "/", Cookie=cookie, Accept="text/html")[0] == 302


def test_made_up_names_and_other_requests_get_nothing(door):
    assert ask(door, "GET", "/", host="localhost:8301")[0] != 200
    assert ask(door, "POST", "/")[0] != 200
    assert ask(door, "GET", "/authelia/../learning", Accept="text/html")[0] != 200


def test_without_the_sign_in_service_nothing_gets_through(door):
    docker("stop", door["authelia"])
    try:
        assert ask(door, "GET", "/", Accept="text/html")[0] == 403
    finally:
        docker("start", door["authelia"])
