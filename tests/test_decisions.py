"""The decision log must stay well-formed, and every live decision must say which test enforces it."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import yaml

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


# --- Decision review checks (added after the 7 Dec 2026 review) -------------------------

ENFORCEMENT = ROOT / "docs" / "decisions" / "enforcement.yaml"
TESTS = ROOT / "tests"
SUPERSEDED = re.compile(r"^Superseded by (B\d+)$")


def enforcement() -> dict:
    return yaml.safe_load(ENFORCEMENT.read_text()) or {}


def live_ids() -> set[str]:
    return {r[0] for r in rows() if not r[4].startswith("Superseded")}


def test_superseded_decisions_point_at_a_real_later_decision():
    ids = {r[0] for r in rows()}
    problems = []
    for cells in rows():
        match = SUPERSEDED.match(cells[4])
        if not match:
            continue
        target = match.group(1)
        if target not in ids:
            problems.append(f"{cells[0]} is superseded by {target}, which doesn't exist")
        elif int(target[1:]) <= int(cells[0][1:]):
            problems.append(f"{cells[0]} is superseded by an earlier decision, {target}")
    assert not problems, "\n".join(problems)


def test_every_live_decision_says_how_it_is_enforced():
    mapped = set(enforcement())
    missing = sorted(live_ids() - mapped, key=lambda d: int(d[1:]))
    assert not missing, (
        f"add these decisions to {ENFORCEMENT.relative_to(ROOT)} with the test that enforces "
        f"them, or a `review` note saying what a person checks instead: {missing}"
    )


def test_enforcement_entries_name_real_decisions():
    unknown = sorted(set(enforcement()) - live_ids())
    assert not unknown, f"enforcement.yaml names decisions that are missing or superseded: {unknown}"


def _test_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_")
    }


def test_enforcement_entries_name_real_tests():
    problems = []
    cache: dict[str, set[str]] = {}
    for did, entry in enforcement().items():
        if not isinstance(entry, dict) or not (entry.get("tests") or entry.get("review")):
            problems.append(f"{did}: needs `tests`, `review`, or both")
            continue
        for ref in entry.get("tests") or []:
            file_name, _, test_name = ref.partition("::")
            path = TESTS / file_name
            if not path.is_file():
                problems.append(f"{did}: {file_name} doesn't exist")
                continue
            names = cache.setdefault(file_name, _test_names(path))
            if test_name not in names:
                problems.append(f"{did}: {ref} doesn't exist")
    assert not problems, "\n".join(problems)
