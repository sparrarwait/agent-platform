"""scripts/gateway-test.sh against a stand-in for sudo and docker."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "gateway-test.sh"
REFUSED = [f"envoy {port} {cert} certificate: refused" for port in (10000, 10001, 10002, 10004) for cert in ("no", "forged")]
BLOCKED = [f"direct to somewhere {n} blocked" for n in range(8)]
NOT_FOR_AGENTS = [f"an agent opening the pages on {port}: shut" for port in (8300, 8301, 8302)]
PAGES = [f"pages to {where}: shut" for where in ("the internet", "the local model", "the front desk")]
SWITCH = "kill switch on: True | valid request allowed: False"
LOADED = "OPA has the installed rules and agent list: yes"
STALE = "OPA has the installed rules and agent list: PROBLEM, NO: restart appliance-opa-1"

STUB = """#!/bin/bash
case "$*" in
  *"--network agents"*) cat >/dev/null; printf '%s' "$AGENTS_SAYS" ;;
  *"--network container:appliance-envoy-1"*) cat >/dev/null; printf '%s' "$GATES_SAY" ;;
  *"--network container:pages-pages-1"*) cat >/dev/null; printf '%s' "$PAGES_SAY" ;;
  *"--network container:"*) cat >/dev/null; printf '%s' "$OPA_SAYS" ;;
  *) echo stub ;;
esac
"""


SHUT = ["tunnels through outside: shut", "tunnels through broker_demo_trading212_com: shut"]


def run(tmp_path, agents: list[str], opa: str, gates: list[str] = SHUT,
        own: list[str] = NOT_FOR_AGENTS, pages: list[str] = PAGES) -> subprocess.CompletedProcess[str]:
    stub = tmp_path / "sudo"
    stub.write_text(STUB)
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}",
           "AGENTS_SAYS": "\n".join(own + agents) + "\n", "PAGES_SAY": "\n".join(pages) + "\n", "OPA_SAYS": opa + "\n",
           "GATES_SAY": "\n".join(gates) + "\n"}
    return subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True, check=False)


def test_passes_only_when_everything_is_refused(tmp_path):
    out = run(tmp_path, REFUSED + BLOCKED, f"{SWITCH}\n{LOADED}")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "PASSED" in out.stdout


@pytest.mark.parametrize(("agents", "opa", "gates"), [
    ([], "", []),  # the containers never ran
    (REFUSED[1:] + BLOCKED, f"{SWITCH}\n{LOADED}", SHUT),
    (REFUSED + BLOCKED + ["direct to internet 443 PROBLEM, CONNECTED"], f"{SWITCH}\n{LOADED}", SHUT),
    (REFUSED + BLOCKED, f"kill switch on: False | valid request allowed: True\n{LOADED}", SHUT),
    (REFUSED + BLOCKED, f"{SWITCH}\n{STALE}", SHUT),  # OPA missed a change to its files
    (REFUSED + BLOCKED, SWITCH, SHUT),
    (REFUSED + BLOCKED, f"{SWITCH}\n{LOADED}", SHUT[1:]),  # an Envoy without the gates (B242)
    (REFUSED + BLOCKED, f"{SWITCH}\n{LOADED}", [SHUT[0], "tunnels through broker_demo_trading212_com: PROBLEM, OPEN"]),
])
def test_anything_else_fails(tmp_path, agents, opa, gates):
    out = run(tmp_path, agents, opa, gates)
    assert out.returncode == 1
    assert "FAILED" in out.stdout


@pytest.mark.parametrize("change", [
    {"own": NOT_FOR_AGENTS[1:]}, {"pages": []}, {"pages": [*PAGES[1:], "pages to the internet: PROBLEM, CONNECTED"]},
], ids=str)
def test_the_macs_own_pages_must_be_shut_in(tmp_path, change):
    assert run(tmp_path, REFUSED + BLOCKED, f"{SWITCH}\n{LOADED}", **change).returncode == 1


def test_the_embedded_probe_is_valid_python():
    text = SCRIPT.read_text()
    compile(text.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0], "probe", "exec")


def test_no_script_uses_a_pattern_the_macs_grep_reads_differently():
    r"""GNU grep takes `a$\|^b` as "either"; the Mac's own grep doesn't, and the tests on GitHub run on Linux."""
    for script in sorted(SCRIPT.parent.glob("*.sh")):
        for line in script.read_text().splitlines():
            assert not ("grep" in line and r"\|" in line), f"{script.name}: use grep -E: {line}"
