"""The principles, the architecture decisions that sit under them, and the risk log (B416 to B418).

config/principles.yaml is the one place the principles are written. This makes the README's list and
docs/decisions/ARCHITECTURE.md from it, and `problems` is the gate that tests/test_principles.py runs.

    python -m agent_platform.principles --write   rewrite the README's list and ARCHITECTURE.md
    python -m agent_platform.principles --check   exit 1 if either is stale or the gate finds a problem

Standard library plus PyYAML only, so CI and the Mac can both run it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
PAGE = ROOT / "docs/decisions/ARCHITECTURE.md"
MARKERS = ("<!-- principles:start (made from config/principles.yaml by agent_platform.principles) -->",
           "<!-- principles:end -->")
ROW = re.compile(r"^\|\s*(B\d+)\s*\|")
SPLIT = 415  # the last decision made before the record was split (B417)
GRACE = dt.timedelta(days=14)  # how long a risk's review may be overdue before the gate refuses
NEEDED = {"id", "name", "bends", "decisions", "because", "limits", "review", "state"}


def principles(root: Path = ROOT) -> dict[str, Any]:
    return yaml.safe_load((root / "config/principles.yaml").read_text())


def risks(root: Path = ROOT) -> list[dict[str, Any]]:
    return yaml.safe_load((root / "config/risks.yaml").read_text())["risks"]


def record(root: Path = ROOT) -> dict[str, str]:
    """Every decision's status, by its number."""
    cells = (line.split("|") for line in (root / "DECISIONS.md").read_text().splitlines() if ROW.match(line))
    return {c[1].strip(): c[-3].strip() for c in cells}


def summaries(root: Path = ROOT) -> dict[str, str]:
    """One plain line for each decision, from the domain files, which is where it is written (B285)."""
    files = sorted((root / "config/domains").glob("*.yaml"))
    return {b: says for f in files for b, says in yaml.safe_load(f.read_text())["today"].items()}


def number(decision: str) -> int:
    return int(decision[1:])


def problems(held: dict[str, Any], log: list[dict[str, Any]], statuses: dict[str, str], lines: dict[str, str],
             today: dt.date) -> list[str]:
    """What the gate refuses. Empty when the principles, their decisions and the risk log agree."""
    found = []
    ids = [p["id"] for p in held["principles"]]
    if ids != [f"P{n}" for n in range(1, len(ids) + 1)]:
        found.append("principles are numbered P1, P2 and so on, in order")
    for p in held["principles"]:
        if p["group"] not in held["groups"] or not p["name"].strip() or not p["says"].strip():
            found.append(f"{p['id']} needs a group from the list, a name and what it says")
        if not p["decisions"]:
            found.append(f"{p['id']} has no decision under it, so nothing shows it is held to")
    homed = [d for p in held["principles"] for d in p["decisions"]]
    found += [f"{d} is under two principles. A decision has one home" for d in sorted({d for d in homed if homed.count(d) > 1})]
    for d in sorted(set(homed), key=number):
        if statuses.get(d) != "Agreed":
            found.append(f"{d} is under a principle, but it isn't an agreed decision in DECISIONS.md")
        elif d not in lines:
            found.append(f"{d} is under a principle, but no domain file has a `today` line that says it plainly")
    for d in sorted(statuses, key=number):
        if number(d) > SPLIT and statuses[d] == "Agreed" and d not in homed:
            found.append(f"{d} is new and under no principle. Add it to one in config/principles.yaml, "
                         "or, if it is not an architecture decision, write it in docs/decisions/CHANGES.md instead")
    if [r["id"] for r in log] != [f"R{n}" for n in range(1, len(log) + 1)]:
        found.append("risks are numbered R1, R2 and so on, in order, and a closed one keeps its number")
    for r in log:
        name = r.get("id", "a risk")
        if missing := NEEDED - set(r):
            found.append(f"{name} is missing: {', '.join(sorted(missing))}")
            continue
        found += [f"{name} bends {p}, which isn't a principle" for p in r["bends"] if p not in ids]
        found += [f"{name} names {d}, which isn't a live decision" for d in r["decisions"] if statuses.get(d) != "Agreed"]
        if not r["because"].strip() or not r["limits"].strip():
            found.append(f"{name} says why it is accepted and what limits the damage")
        if r["state"] == "closed":
            if not str(r.get("closed", "")).strip():
                found.append(f"{name} is closed, so `closed` says when and why")
        elif r["state"] != "open":
            found.append(f"{name} is open or closed")
        elif dt.date.fromisoformat(str(r["review"])) + GRACE < today:
            found.append(f"{name} was due a review on {r['review']}. Close it, or keep it with a new date")
    return found


def readme_block(held: dict[str, Any]) -> str:
    lines = [MARKERS[0], ""]
    for group in held["groups"]:
        lines += [f"**{group}**", ""]
        lines += [f"{p['id'][1:]}. **{p['name']}.** {p['says']}" for p in held["principles"] if p["group"] == group]
        lines.append("")
    return "\n".join([*lines, MARKERS[1]])


def with_block(readme: str, held: dict[str, Any]) -> str:
    before, rest = readme.split(MARKERS[0])
    return before + readme_block(held) + rest.split(MARKERS[1])[1]


def page(held: dict[str, Any], log: list[dict[str, Any]], lines: dict[str, str]) -> str:
    """The architecture decisions, each under the principle it serves, and what is accepted against each."""
    count = sum(len(p["decisions"]) for p in held["principles"])
    intro = (f"These {count} decisions are the ones the platform's design rests on. Each sits under the one principle "
             "it serves most. The whole record, with why each was made and what was rejected, is "
             "[DECISIONS.md](../../DECISIONS.md). Smaller choices are in [CHANGES.md](CHANGES.md).")
    made = ("Made from `config/principles.yaml`, `config/risks.yaml` and the domain files by "
            "`python -m agent_platform.principles --write`. Do not edit it by hand.")
    out = ["# Architecture decisions, by principle", "", made, "", intro, ""]
    for group in held["groups"]:
        out += [f"## {group}", ""]
        for p in (p for p in held["principles"] if p["group"] == group):
            out += [f"### {p['id'][1:]}. {p['name']}", "", p["says"], "", "| Decision | What it says |", "|---|---|"]
            out += [f"| {d} | {lines[d]} |" for d in p["decisions"]]
            bent = [r for r in log if p["id"] in r["bends"] and r["state"] == "open"]
            if bent:
                out += ["", "Accepted against this principle:", ""]
                out += [f"- **{r['id']}. {r['name']}** ({', '.join(r['decisions'])}). {r['because']} "
                        f"Looked at again on {r['review']}." for r in bent]
            out.append("")
    other = [r for r in log if not r["bends"] and r["state"] == "open"]
    if other:
        out += ["## Other risks accepted", ""]
        out += [f"- **{r['id']}. {r['name']}** ({', '.join(r['decisions'])}). {r['because']} "
                f"Looked at again on {r['review']}." for r in other]
        out.append("")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--write", action="store_true", help="rewrite the README's list and ARCHITECTURE.md")
    what.add_argument("--check", action="store_true", help="exit 1 if either is stale or the gate finds a problem")
    args = parser.parse_args()
    held, log, lines = principles(), risks(), summaries()
    found = problems(held, log, record(), lines, dt.datetime.now(dt.UTC).date())
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return 1
    if args.write:
        README.write_text(with_block(README.read_text(), held))
        PAGE.write_text(page(held, log, lines))
        print(f"wrote {README} and {PAGE}")
        return 0
    stale = README.read_text() != with_block(README.read_text(), held) or PAGE.read_text() != page(held, log, lines)
    if stale:
        print("The README's principles or ARCHITECTURE.md is stale. Run with --write.", file=sys.stderr)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
