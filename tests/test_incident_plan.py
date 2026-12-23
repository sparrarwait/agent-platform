"""docs/incident-plan.md must name every secret, and start every incident by stopping the agents."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agent_platform.appliance import killswitch
from agent_platform.secrets import fetch

ROOT = Path(__file__).resolve().parent.parent
PLAN = (ROOT / "docs" / "incident-plan.md").read_text()
SECTIONS = dict(part.split("\n", 1) for part in PLAN.split("\n## ")[1:])


def test_the_plan_says_where_to_revoke_every_secret():
    menu = (ROOT / "scripts" / "new-secret.sh").read_text().split("<<'TXT'", 1)[1].split("\nTXT", 1)[0]
    names = set(re.findall(r"^  ([a-z0-9-]+) {2,}", menu, re.MULTILINE)) | fetch.ALLOWED_SECRETS
    assert len(names) >= 7
    rows = {m.group(1): m.group(2) for m in re.finditer(r"^\| `([a-z0-9-]+)`[^|]*\|[^|]*\|([^|]*)\|", SECTIONS["Who revokes what"], re.MULTILINE)}
    assert names <= set(rows), f"no revocation step for {sorted(names - set(rows))}"
    assert all(where.strip() for where in rows.values())


@pytest.mark.parametrize(("incident", "first"), [
    ("An agent is misbehaving or taken over", "Kill switch on"),
    ("An order nobody meant to place", "Kill switch on"),
    ("A key or password has leaked", "Kill switch on"),
    ("Software we use turns out to be malicious", "Kill switch on"),
    ("The Mac is stolen", "Trading 212"),  # the switch is on the Mac, so the broker's key goes first
])
def test_every_incident_starts_by_stopping_the_agents(incident, first):
    assert re.search(r"^1\. \*\*" + first, SECTIONS[incident], re.MULTILINE)


def test_the_kill_switch_command_is_the_real_one():
    command = SECTIONS["Step one, always: the kill switch"]
    assert f"killswitch on --file {killswitch.DEFAULT}" in command
