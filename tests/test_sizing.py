"""The sizes suggested for the containers, and what that leaves for the model (decision B433)."""

from __future__ import annotations

import json
import plistlib
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from agent_platform.host import sizing, telemetry_day

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2027, 1, 2, 3, 5, tzinfo=UTC)
SPLIT = sizing.Split(total=32, macos=5, model=12, containers=9, sandpit=4)


def figures(held: dict[str, tuple[float, int]], hours: float = 200.0):
    def ask(query: str, at: datetime):
        for words, pick in (("limit_bytes", 1), ("count_over_time", None), ("max_over_time", 0)):
            if words in query:
                return [({"container": name}, hours if pick is None else row[pick] * sizing.MB) for name, row in held.items()]
        raise AssertionError(query)
    return ask


@pytest.mark.parametrize(("peak", "limit", "hours", "wanted"), [
    (100, 1024, 200, 192),  # 100 is under 70% of 192
    (100, 1024, 24, 1024),  # one quiet day proves nothing
    (150, 256, 200, 256),  # near enough already
    (230, 256, 24, 384),  # too tight is acted on at once
])
def test_a_limit_follows_the_most_a_container_held(peak, limit, hours, wanted):
    assert sizing.size("news", peak, limit, hours).wanted == wanted


def test_a_burst_the_measuring_misses_keeps_its_room():
    assert sizing.size("appliance-litellm", 400, 2048, 300).wanted == 2048


def test_the_floors_name_real_containers_and_their_own_limits():
    limits = {}
    for path in (ROOT / "mac").glob("*/compose.yaml"):
        stack = yaml.safe_load(path.read_text())
        limits |= {f"{stack.get('name')}-{name}": s.get("mem_limit") for name, s in stack["services"].items()}
    for name, floor in sizing.FLOORS.items():
        size, unit = re.fullmatch(r"(\d+)([mg])", limits[name]).groups()
        assert int(size) * (1024 if unit == "g" else 1) >= floor


def test_the_plan_says_what_the_machine_needs_and_what_that_leaves_the_model():
    held = {"appliance-litellm": (900, 2048), "monitoring-loki": (200, 1024), "monitoring-prometheus": (400, 1024)}
    lines = [json.dumps({"at": at, "job": "chaos", "where": where, "memory_mb": mb}) for at, where, mb in (
        ("2027-01-01T05:00:00+00:00", "container", 90.0), ("2026-12-01T05:00:00+00:00", "container", 900.0),
        ("2027-01-01T05:00:00+00:00", "mac", 800.0))] + ['{"at": "2027']
    found = sizing.plan(figures(held), lines, SPLIT, NOW)
    assert {s.name: s.wanted for s in found.sizes} == {
        "appliance-litellm": 2048, "monitoring-loki": 320, "monitoring-prometheus": 576}
    assert found.one_run == {"chaos": 90.0}  # neither a job on the Mac nor one from a month ago
    assert found.machine == 6 and found.model == 17  # 2944 + 768 + 512 + 1024 MB, rounded up
    assert "Virtual machine: 9 GB now, 6 GB needed" in sizing.report(found)
    assert {g.name: g.value / sizing.GB for g in sizing.gauges(found)} == {
        "platform_memory_machine_bytes": 9, "platform_memory_machine_needed_bytes": 6}


def test_nothing_measured_suggests_nothing():
    with pytest.raises(telemetry_day.DayError):
        sizing.plan(lambda q, at: [], [], SPLIT, NOW)


def test_the_night_and_the_script_are_given_the_macs_real_split(tmp_path):
    budget = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())
    want = {"--total-gb": "total_memory_gb", "--macos-gb": "macos_reserve_gb", "--model-gb": "model_budget_gb",
            "--containers-gb": "colima_memory_gb", "--sandpit-gb": "sandpit_memory_gb"}
    text = (ROOT / "mac/ansible/roles/monitoring/templates/telemetry-day.plist.j2").read_text()
    args = plistlib.loads(text.encode())["ProgramArguments"]
    assert all(args[args.index(flag) + 1] == f"{{{{ {name} }}}}" for flag, name in want.items())

    script = (ROOT / "scripts/memory-sizes.sh").read_text().replace("sudo cat /var/log/agent-platform/jobs.log", "echo")
    script = script.replace("/opt/homebrew/bin/python3.12", "echo").replace('cd "$(dirname "$0")/.."', f"cd {ROOT}")
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout
    assert all(f"{flag} {budget[name]}" in done for flag, name in want.items())


def test_the_whole_mac_is_shown_even_when_a_figure_is_missing():
    text = sizing.whole_mac(lambda q, at: [] if "swap" in q else [({}, 20.0 * sizing.GB)], NOW)
    assert "most in a week: 20.0 GB" in text and "0 to 24 hours ago: not measured" in text
