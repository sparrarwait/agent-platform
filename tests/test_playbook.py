"""The day one playbook re-evaluates itself on every pull request and every merge to main.

docs/day-one-playbook.md says how far each increment has got, and docs/mac-setup.md says
what to expect on the day. Both go stale silently when code moves on, so CI checks them
against the repository itself:

- each inventory row's "Today" agrees with the `state` of its decisions in
  docs/decisions/enforcement.yaml;
- every link into the setup guide lands on a real step;
- the secret count the guide tells Chris to expect matches what the fetcher delivers;
- every step of "Your actions when the Mac arrives" names a real setup step.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
PLAYBOOK = (ROOT / "docs" / "day-one-playbook.md").read_text()
SETUP = (ROOT / "docs" / "mac-setup.md").read_text()
ENFORCEMENT = yaml.safe_load((ROOT / "docs" / "decisions" / "enforcement.yaml").read_text())
BUILT = {"built", "deployed"}


def inventory() -> list[tuple[str, list[str], str]]:
    """(increment, B decisions, Today) for each row of "What gets deployed"."""
    section = PLAYBOOK.split("## What gets deployed", 1)[1].split("\n## ", 1)[0]
    rows = []
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or cells[0] == "Wave" or set(cells[1]) <= {"-"}:
            continue
        rows.append((cells[1], decisions(cells[2]), cells[3]))
    return rows


def decisions(text: str) -> list[str]:
    ids: list[str] = []
    text = re.sub(r"\([^)]*\)", "", text)  # "(and B112, reserved)" is a note, not a claim
    for part in re.split(r",\s*", text):
        m = re.fullmatch(r"B(\d+) to B(\d+)", part.strip())
        if m:
            ids += [f"B{n}" for n in range(int(m.group(1)), int(m.group(2)) + 1)]
        elif re.fullmatch(r"B\d+", part.strip()):
            ids.append(part.strip())
    return ids


def setup_steps() -> dict[int, str]:
    """Step number -> GitHub's anchor for that heading."""
    steps = {}
    for m in re.finditer(r"^## (\d+)\. (.+)$", SETUP, re.MULTILINE):
        title = f"{m.group(1)}. {m.group(2)}".lower()
        anchor = re.sub(r"[^a-z0-9 -]", "", title).replace(" ", "-")
        steps[int(m.group(1))] = anchor
    return steps


ROWS = inventory()


def test_the_inventory_parses():
    assert len(ROWS) >= 25
    assert all(today for _, _, today in ROWS)


@pytest.mark.parametrize("increment, ids, today", ROWS, ids=[r[0] for r in ROWS])
def test_today_agrees_with_enforcement_yaml(increment, ids, today):
    states = {d: (ENFORCEMENT.get(d) or {}).get("state") for d in ids}
    unknown = [d for d, s in states.items() if s is None]
    assert not unknown, f"{increment}: {unknown} have no entry in enforcement.yaml"
    if today == "deployed":
        assert all(s == "deployed" for s in states.values()), f"{increment} says deployed: {states}"
    elif today == "built":
        behind = {d: s for d, s in states.items() if s not in BUILT}
        assert not behind, f"{increment} says built, but these are not: {behind}"
    elif today == "planned":
        if states:
            assert any(s == "planned" for s in states.values()), (
                f"{increment} says planned, but every decision is built or deployed: update Today")


def test_links_into_the_setup_guide_land_on_real_steps():
    anchors = set(setup_steps().values())
    for anchor in re.findall(r"mac-setup\.md#([a-z0-9-]+)", PLAYBOOK):
        assert anchor in anchors, f"#{anchor} is not a heading in docs/mac-setup.md"


def test_step_numbers_mentioned_exist():
    steps = setup_steps()
    for text, name in ((PLAYBOOK, "playbook"), (SETUP, "setup guide")):
        for n in re.findall(r"\bsteps? (\d+)\b", text) + re.findall(r"\bsteps \d+ (?:to|and) (\d+)\b", text):
            assert int(n) in steps, f"{name} mentions step {n}, which does not exist"


def test_the_expected_secret_count_matches_the_fetcher():
    from agent_platform.identity import registry
    from agent_platform.secrets import fetch

    settings = fetch.Settings("v", "uk-london-1", *(Path("/x") / n for n in
                              ("config", "oci", "appliance", "agents")), ROOT / "config" / "agents.yaml",
                              Path("/x/monitoring"))
    expected = len(fetch.plan(settings, registry.load(ROOT / "config" / "agents.yaml")))
    claims = re.findall(r"Delivered (\d+) secret file", PLAYBOOK + SETUP)
    assert claims, "the docs should say what the fetch prints"
    assert {int(c) for c in claims} == {expected}, f"the fetcher delivers {expected} files"


def test_your_actions_name_real_setup_steps():
    section = PLAYBOOK.split("## Your actions when the Mac arrives", 1)[1].split("\n## ", 1)[0]
    steps = setup_steps()
    named = [int(n) for n in re.findall(r"\(step (\d+)\)", section)]
    assert named, "each action points at its setup step"
    assert set(named) <= set(steps)
    assert named == sorted(named), "actions follow the setup guide's order"
