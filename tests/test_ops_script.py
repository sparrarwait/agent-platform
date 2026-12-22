"""scripts/ops-test.sh against a stand-in for sudo, docker and the kill switch file."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ops-test.sh"
STUB = """#!/bin/bash
case "$*" in
  *"cat /Users/platform/appliance/state"*)
    n=$(cat "$STATE/reads" 2>/dev/null || echo 0); echo $((n + 1)) > "$STATE/reads"
    if [[ $n -gt 0 && -n "${AFTER:-}" ]]; then echo "$AFTER"; else echo "$SWITCH"; fi ;;
  *".State.Running"*) echo "${RUNNING:-true}" ;;
  *"docker run"*) cat >/dev/null; exit "${REACH:-0}" ;;
  *"exec -i"*) cat >/dev/null; exit "${ROUTES:-0}" ;;
  *"docker logs"*) echo "refused: the kill switch is probably on" ;;
  *tail*) echo '{"kind": "ops.triage"}' ;;
esac
"""


def run(tmp_path, mode, **env):
    (tmp_path / "sudo").write_text(STUB)
    (tmp_path / "sudo").chmod(0o755)
    (tmp_path / "sleep").write_text("#!/bin/sh\n")
    (tmp_path / "sleep").chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STATE": str(tmp_path), **env}
    return subprocess.run([str(SCRIPT), mode], env=env, capture_output=True, text=True, check=False, timeout=60)


ON, OFF, BY_OPS = '{"engaged": true}', '{"engaged": false}', '{"engaged": true, "by": "ops"}'


def test_check_passes_when_everything_answers(tmp_path):
    out = run(tmp_path, "check", SWITCH=ON)
    assert out.returncode == 0 and "PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.parametrize("env", [{"SWITCH": OFF}, {"SWITCH": ON, "RUNNING": "false"}, {"SWITCH": ON, "REACH": "1"}])
def test_check_fails_on_any_problem(tmp_path, env):
    out = run(tmp_path, "check", **env)
    assert out.returncode == 1 and "PROBLEM" in out.stdout and "PASSED" not in out.stdout


def test_drill_passes_when_ops_engages_the_switch(tmp_path):
    out = run(tmp_path, "drill", SWITCH=OFF, AFTER=BY_OPS)
    assert out.returncode == 0 and "PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.parametrize("env", [{"SWITCH": ON}, {"SWITCH": OFF}, {"SWITCH": OFF, "AFTER": ON},
                                 {"SWITCH": OFF, "AFTER": BY_OPS, "ROUTES": "1"}])
def test_drill_fails_otherwise(tmp_path, env):
    out = run(tmp_path, "drill", **env)
    assert out.returncode == 1 and "PASSED" not in out.stdout
    if env["SWITCH"] == ON:
        assert "raised the pretend alert" not in out.stdout


def test_the_embedded_programs_are_valid_python():
    programs = re.findall(r"<<'PY'\n(.*?)\nPY\n", SCRIPT.read_text(), re.DOTALL)
    assert len(programs) == 2
    for program in programs:
        compile(program, "ops-test", "exec")
