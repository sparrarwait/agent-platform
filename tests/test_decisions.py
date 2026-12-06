"""The decision log must stay well-formed: unique IDs, a reason and a rejected alternative."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DECISIONS = ROOT / "DECISIONS.md"
STATUSES = {"Proposed", "Agreed"}
ROW = re.compile(r"^\|\s*(B\d+)\s*\|")


def rows() -> list[list[str]]:
    parsed = []
    for line in DECISIONS.read_text().splitlines():
        if ROW.match(line):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            parsed.append(cells)
    return parsed


def test_decision_log_has_entries():
    assert rows(), "DECISIONS.md has no B-numbered decisions"


def test_decision_ids_are_unique():
    ids = [r[0] for r in rows()]
    dupes = {i for i in ids if ids.count(i) > 1}
    assert not dupes, f"duplicate decision IDs: {sorted(dupes)}"


def test_every_decision_is_complete():
    problems = []
    for cells in rows():
        if len(cells) != 6:
            problems.append(f"{cells[0]}: expected 6 columns, found {len(cells)}")
            continue
        did, decision, why, rejected, status, date = cells
        if not decision or not why:
            problems.append(f"{did}: needs a decision and a reason")
        if not rejected:
            problems.append(f"{did}: record at least one rejected alternative")
        if status not in STATUSES and not status.startswith("Superseded by B"):
            problems.append(f"{did}: unknown status {status!r}")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            problems.append(f"{did}: date must be YYYY-MM-DD, got {date!r}")
    assert not problems, "\n".join(problems)
