"""Map NIST and NCSC controls to the decisions and tests that meet them, and report the gaps.

The map lives in docs/compliance/controls.yaml. Each control names the decisions (from
DECISIONS.md) and tests that provide evidence for it, and a status. A decision's tests come
from docs/decisions/enforcement.yaml, so evidence is never written down twice.

    python -m agent_platform.compliance            # rewrite docs/compliance/REPORT.md
    python -m agent_platform.compliance --summary  # print the summary table (for CI)
    python -m agent_platform.compliance --check    # exit 1 if the map is invalid or the report is stale

Standard library plus PyYAML only, so CI and the Mac can both run it.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONTROLS = ROOT / "docs" / "compliance" / "controls.yaml"
REPORT = ROOT / "docs" / "compliance" / "REPORT.md"
DECISIONS = ROOT / "DECISIONS.md"
ENFORCEMENT = ROOT / "docs" / "decisions" / "enforcement.yaml"
TESTS = ROOT / "tests"

# What each status means, in the order the report lists them.
STATUSES = {
    "met": "a test in CI proves it",
    "partial": "some of it is proven by tests; the gap says what is missing",
    "gap": "nothing meets it yet; the gap says what would",
    "review": "only a person can check it; the note says what to check",
    "inherited": "the cloud provider meets it; the note names their evidence",
    "not_applicable": "does not apply to a one-person platform; the note says why",
}
NEEDS_GAP = {"partial", "gap"}
NEEDS_NOTE = {"review", "inherited", "not_applicable"}
NEEDS_EVIDENCE = {"met", "partial"}
COVERAGE = {"full", "selection"}
# Standards move. After this many days without a re-check of versions, CI fails.
MAX_REVIEW_AGE_DAYS = 400

_DECISION_ROW = re.compile(r"^\|\s*(B\d+)\s*\|")


@dataclass
class Control:
    id: str
    framework: str
    title: str
    status: str
    decisions: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)
    note: str = ""
    gap: str = ""
    evidence: list[str] = field(default_factory=list)  # tests resolved via decisions, plus direct
    deployed: bool = False  # every decision it cites is running on the live system
    waiting: list[str] = field(default_factory=list)  # the decisions it cites that are not


def load(path: Path = CONTROLS) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def live_decisions(path: Path = DECISIONS) -> set[str]:
    live = set()
    for line in path.read_text().splitlines():
        if _DECISION_ROW.match(line):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 5 and not cells[4].startswith("Superseded"):
                live.add(cells[0])
    return live


def decision_tests(path: Path = ENFORCEMENT) -> dict[str, list[str]]:
    data = yaml.safe_load(path.read_text()) or {}
    return {did: list((entry or {}).get("tests") or []) for did, entry in data.items()}


def decision_states(path: Path = ENFORCEMENT) -> dict[str, str]:
    data = yaml.safe_load(path.read_text()) or {}
    return {did: str((entry or {}).get("state", "")) for did, entry in data.items()}


def existing_tests(tests_dir: Path = TESTS) -> set[str]:
    names = set()
    for path in sorted(tests_dir.glob("test_*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_"):
                names.add(f"{path.name}::{node.name}")
    return names


def controls(data: dict, enforced: dict[str, list[str]], states: dict[str, str] | None = None) -> list[Control]:
    states = states or {}
    out = []
    for raw in data.get("controls") or []:
        raw = raw or {}
        cid = str(raw.get("id", ""))
        c = Control(
            id=cid,
            framework=cid.split(":", 1)[0],
            title=str(raw.get("title", "")),
            status=str(raw.get("status", "")),
            decisions=[str(d) for d in raw.get("decisions") or []],
            tests=[str(t) for t in raw.get("tests") or []],
            note=str(raw.get("note", "") or "").strip(),
            gap=str(raw.get("gap", "") or "").strip(),
        )
        seen: dict[str, None] = {}
        for did in c.decisions:
            for t in enforced.get(did, []):
                seen.setdefault(t, None)
        for t in c.tests:
            seen.setdefault(t, None)
        c.evidence = list(seen)
        c.waiting = [d for d in c.decisions if states.get(d) != "deployed"]
        c.deployed = bool(c.decisions) and not c.waiting
        out.append(c)
    return out


def validate(
    data: dict,
    live: set[str],
    enforced: dict[str, list[str]],
    tests: set[str],
    today: dt.date | None = None,
    states: dict[str, str] | None = None,
) -> list[str]:
    """Every problem with the map, as one line each. An empty list means it is valid."""
    today = today or dt.date.today()
    problems: list[str] = []
    frameworks = data.get("frameworks") or {}
    if not frameworks:
        return ["controls.yaml has no frameworks"]

    for key, fw in frameworks.items():
        fw = fw or {}
        for needed in ("title", "version", "source", "coverage", "checked"):
            if not fw.get(needed):
                problems.append(f"framework {key}: needs `{needed}`")
        if fw.get("coverage") not in COVERAGE:
            problems.append(f"framework {key}: coverage must be one of {sorted(COVERAGE)}")
        if fw.get("coverage") == "selection" and not fw.get("why"):
            problems.append(f"framework {key}: a selection needs `why` (what was left out and why)")
        if fw.get("coverage") == "full" and not fw.get("ids"):
            problems.append(f"framework {key}: full coverage needs the list of `ids` to check against")
        checked = fw.get("checked")
        if isinstance(checked, str):
            try:
                checked = dt.date.fromisoformat(checked)
            except ValueError:
                problems.append(f"framework {key}: checked must be YYYY-MM-DD")
                checked = None
        if isinstance(checked, dt.date) and (today - checked).days > MAX_REVIEW_AGE_DAYS:
            problems.append(
                f"framework {key}: versions last checked {checked}, over {MAX_REVIEW_AGE_DAYS} days "
                "ago; check for a new version, update the map, then bump `checked`"
            )

    cs = controls(data, enforced)
    ids = [c.id for c in cs]
    for dupe in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"{dupe}: listed more than once")

    for c in cs:
        where = c.id or "(control with no id)"
        if c.framework not in frameworks or ":" not in c.id:
            problems.append(f"{where}: id must be `<framework>:<control>` with a framework from the list")
        if not c.title:
            problems.append(f"{where}: needs a title")
        if c.status not in STATUSES:
            problems.append(f"{where}: unknown status {c.status!r}; use one of {list(STATUSES)}")
            continue
        for did in c.decisions:
            if did not in live:
                problems.append(f"{where}: decision {did} is missing or superseded")
        planned = [d for d in c.decisions if (states or {}).get(d) == "planned"]
        if c.status == "met" and planned:
            problems.append(f"{where}: `met` can't rest on {', '.join(planned)}, which isn't built yet")
        for t in c.tests:
            if t not in tests:
                problems.append(f"{where}: test {t} doesn't exist")
        if c.status in NEEDS_EVIDENCE and not c.evidence:
            problems.append(f"{where}: `{c.status}` needs at least one test, directly or through a decision")
        if c.status in NEEDS_GAP and not c.gap:
            problems.append(f"{where}: `{c.status}` needs a `gap` saying what is missing")
        if c.status in NEEDS_NOTE and not c.note:
            problems.append(f"{where}: `{c.status}` needs a `note`")
        if c.status == "met" and c.gap:
            problems.append(f"{where}: `met` with a gap is `partial`")

    for key, fw in frameworks.items():
        if (fw or {}).get("coverage") != "full":
            continue
        expected = {f"{key}:{i}" for i in fw.get("ids") or []}
        mapped = {c.id for c in cs if c.framework == key}
        for missing in sorted(expected - mapped):
            problems.append(f"{missing}: in the framework's id list but not mapped")
        for extra in sorted(mapped - expected):
            problems.append(f"{extra}: mapped but not in the framework's id list")
    return problems


# --- the reporting app's page (B355) -----------------------------------------------------

_OPEN = {"gap": "Not met", "partial": "Partly", "review": "You check"}


def page(root: Path = ROOT) -> dict[str, list[dict]]:
    """What the Compliance page shows: a row for each standard and for each thing not fully met.

    Controls that share a theme and a `plain` sentence are one row. An open control with no sentence
    or theme raises ValueError, so none can drop off the page unnoticed.
    """
    data = load(root / "docs" / "compliance" / "controls.yaml")
    enforced_file = root / "docs" / "decisions" / "enforcement.yaml"
    cs = controls(data, decision_tests(enforced_file), decision_states(enforced_file))
    raw = {str(r.get("id")): r for r in data.get("controls") or []}
    themes = data.get("themes") or {}
    standards = []
    for place, (key, fw) in enumerate(data["frameworks"].items(), 1):
        mine = [c for c in cs if c.framework == key]
        n = _counts(mine)
        standards.append({
            "id": key, "place": place, "name": fw.get("short") or fw["title"], "about": fw.get("about", ""),
            "met": n["met"], "partly": n["partial"], "not_met": n["gap"], "you_check": n["review"],
            "inherited": n["inherited"], "not_applicable": n["not_applicable"],
            "not_running": sum(c.status == "met" and bool(c.waiting) for c in mine),
        })
    order = list(themes)
    rows: dict[tuple[int, str, str], dict] = {}
    for c in cs:
        if c.status not in _OPEN:
            continue
        plain, theme = raw[c.id].get("plain"), raw[c.id].get("theme")
        if not plain or (c.status != "review" and theme not in themes):
            raise ValueError(f"{c.id}: needs a `plain` sentence, and a partial or gap control a known `theme`")
        kind = "check" if c.status == "review" else "open"
        rank = 0 if kind == "check" else order.index(theme)
        row = rows.setdefault((rank if kind == "open" else len(order), plain, c.status), {
            "kind": kind, "theme": themes[theme]["title"] if kind == "open" else "",
            "why": themes[theme].get("why", "") if kind == "open" else "", "status": _OPEN[c.status],
            "what": plain, "controls": [],
        })
        row["controls"].append(c.id)
    ordered = sorted(rows.items(), key=lambda item: (item[0][0], item[1]["status"] != "Not met"))
    items = [{**row, "place": place, "controls": ", ".join(row["controls"])}
             for place, (_, row) in enumerate(ordered, 1)]
    return {"compliance_standards": standards, "compliance_items": items}


# --- the report -------------------------------------------------------------------------


def _counts(cs: list[Control]) -> Counter:
    return Counter(c.status for c in cs)


def summary(data: dict, cs: list[Control]) -> str:
    cols = list(STATUSES)
    lines = [
        "| Framework | Version | Controls | " + " | ".join(s.replace("_", " ") for s in cols) + " |",
        "|---|---|---|" + "---|" * len(cols),
    ]
    total: Counter = Counter()
    for key, fw in data["frameworks"].items():
        mine = [c for c in cs if c.framework == key]
        n = _counts(mine)
        total += n
        lines.append(
            f"| {fw['title']} | {fw['version']} | {len(mine)} | "
            + " | ".join(str(n.get(s, 0)) for s in cols)
            + " |"
        )
    lines.append(
        f"| **All** | | **{len(cs)}** | " + " | ".join(f"**{total.get(s, 0)}**" for s in cols) + " |"
    )
    return "\n".join(lines)


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _running(c: Control) -> str:
    """Is it in force? Empty when the control cites no decision, so there is nothing to deploy."""
    if not c.decisions:
        return ""
    return "yes" if c.deployed else f"waiting for {', '.join(c.waiting)}"


def render(data: dict, cs: list[Control]) -> str:
    met = [c for c in cs if c.status == "met"]
    out = [
        "# Compliance report",
        "",
        "Generated by `python -m agent_platform.compliance` from "
        "[controls.yaml](controls.yaml). Do not edit by hand: CI fails if this file is out of "
        "date. The map shows evidence that a control is designed in and tested; it is not a "
        "certification.",
        "",
        "## Summary",
        "",
        summary(data, cs),
        "",
        f"Of the {len(met)} met controls, {sum(c.deployed for c in met)} rest only on decisions that are "
        f"deployed (running and checked on the live system), and {sum(not c.decisions for c in met)} on "
        f"documents that tests check. The other {sum(bool(c.waiting) for c in met)} are met in code and "
        "tests, but part of them isn't running yet: the Deployed column names the decisions they wait "
        "for, from `state` in [enforcement.yaml](../decisions/enforcement.yaml).",
        "",
        "Statuses: " + "; ".join(f"**{s.replace('_', ' ')}**: {m}" for s, m in STATUSES.items()) + ".",
        "",
        "## Gaps to close",
        "",
    ]
    gaps = [c for c in cs if c.status in NEEDS_GAP]
    if gaps:
        out += ["| Control | Status | What is missing |", "|---|---|---|"]
        out += [f"| {c.id} {_cell(c.title)} | {c.status} | {_cell(c.gap)} |" for c in gaps]
    else:
        out.append("None.")
    out += ["", "## Checked by a person", "", "| Control | What to check |", "|---|---|"]
    out += [f"| {c.id} {_cell(c.title)} | {_cell(c.note)} |" for c in cs if c.status == "review"]
    out += ["", "## Standards", ""]
    for key, fw in data["frameworks"].items():
        out.append(
            f"- **{key}**: [{fw['title']}]({fw['source']}), {fw['version']}; "
            f"{fw['coverage']} coverage; versions checked {fw['checked']}."
            + (f" {_cell(fw['why'])}" if fw.get("why") else "")
            + (f" {_cell(fw['note'])}" if fw.get("note") else "")
        )
    for key, fw in data["frameworks"].items():
        out += ["", f"## {fw['title']}", "", "| Control | Status | Deployed | Decisions | Tests | Notes |", "|---|---|---|---|---|---|"]
        for c in (c for c in cs if c.framework == key):
            notes = " ".join(x for x in (c.note, f"Gap: {c.gap}" if c.gap else "") if x)
            tests = "<br>".join(f"`{t}`" for t in c.evidence)
            out.append(
                f"| {c.id.split(':', 1)[1]} {_cell(c.title)} | {c.status} | {_running(c)} "
                f"| {', '.join(c.decisions)} | {tests} | {_cell(notes)} |"
            )
    return "\n".join(out) + "\n"


def build() -> tuple[dict, list[Control], list[str]]:
    data = load()
    enforced = decision_tests()
    states = decision_states()
    problems = validate(data, live_decisions(), enforced, existing_tests(), states=states)
    return data, controls(data, enforced, states), problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--summary", action="store_true", help="print the summary table")
    mode.add_argument("--check", action="store_true", help="fail if the map is invalid or the report is stale")
    args = parser.parse_args(argv)

    data, cs, problems = build()
    if problems:
        print("controls.yaml has problems:\n" + "\n".join(f"  {p}" for p in problems), file=sys.stderr)
        return 1
    if args.summary:
        print(summary(data, cs))
        return 0
    text = render(data, cs)
    if args.check:
        if not REPORT.is_file() or REPORT.read_text() != text:
            print(f"{REPORT.relative_to(ROOT)} is out of date: run python -m agent_platform.compliance", file=sys.stderr)
            return 1
        return 0
    REPORT.write_text(text)
    print(f"wrote {REPORT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
