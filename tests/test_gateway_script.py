"""scripts/gateway-test.sh against a stand-in for sudo and docker."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "gateway-test.sh"
REFUSED = [f"envoy {port} {cert} certificate: refused" for port in (10000, 10001, 10002) for cert in ("no", "forged")]
BLOCKED = [f"direct to somewhere {n} blocked" for n in range(8)]
SWITCH = "kill switch on: True | valid request allowed: False"
LOADED = "OPA has the installed rules and agent list: yes"
STALE = "OPA has the installed rules and agent list: PROBLEM, NO: restart appliance-opa-1"

STUB = """#!/bin/bash
case "$*" in
  *"--network agents"*) cat >/dev/null; printf '%s' "$AGENTS_SAYS" ;;
  *"--network container:"*) cat >/dev/null; printf '%s' "$OPA_SAYS" ;;
  *) echo stub ;;
esac
"""


def run(tmp_path, agents: list[str], opa: str) -> subprocess.CompletedProcess[str]:
    stub = tmp_path / "sudo"
    stub.write_text(STUB)
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}",
           "AGENTS_SAYS": "\n".join(agents) + "\n", "OPA_SAYS": opa + "\n"}
    return subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True, check=False)


def test_passes_only_when_everything_is_refused(tmp_path):
    out = run(tmp_path, REFUSED + BLOCKED, f"{SWITCH}\n{LOADED}")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "PASSED" in out.stdout


@pytest.mark.parametrize(("agents", "opa"), [
    ([], ""),  # the containers never ran
    (REFUSED[1:] + BLOCKED, f"{SWITCH}\n{LOADED}"),
    (REFUSED + BLOCKED + ["direct to internet 443 PROBLEM, CONNECTED"], f"{SWITCH}\n{LOADED}"),
    (REFUSED + BLOCKED, f"kill switch on: False | valid request allowed: True\n{LOADED}"),
    (REFUSED + BLOCKED, f"{SWITCH}\n{STALE}"),  # OPA missed a change to its files
    (REFUSED + BLOCKED, SWITCH),
])
def test_anything_else_fails(tmp_path, agents, opa):
    out = run(tmp_path, agents, opa)
    assert out.returncode == 1
    assert "FAILED" in out.stdout


def test_the_embedded_probe_is_valid_python():
    text = SCRIPT.read_text()
    compile(text.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0], "probe", "exec")
