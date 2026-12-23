"""Pick real runs of the ops agent that would make good test cases (decision B173).

    python -m agent_platform.evals.propose --journal J

Code picks, never the agent: at most three a week, the most telling first, and one ordinary run
if there is room, so the set isn't only hard days. The nightly test makes the pick once a week
and writes it to the journal. This command prints the newest pick as drafts for
config/ops-eval.yaml. A draft holds real log lines and the repository is public, so it is
rewritten without private details, given its expected answer, and approved by Chris in a pull request.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from agent_platform.agents.ops.jobs import DRILL
from agent_platform.journal import Event, Journal

ACTOR = "spiffe://platform/system/agent-eval"
OPS = "spiffe://platform/agent/ops"
KIND = "agent.eval_proposed"
MOST = 3
EVERY = timedelta(days=7)


def why(verdict: dict[str, Any]) -> tuple[int, str]:
    """How telling a run is (0 is most), and the reason in words."""
    if verdict.get("engage_kill_switch"):
        return 0, "it chose the kill switch"
    if verdict.get("model") is None:
        return 1, "it had no usable answer"
    if verdict["model"] == "local":
        return 2, "Claude couldn't answer, so the local model did"
    if verdict.get("problems"):
        return 3, "part of the evidence was missing"
    return 4, "an ordinary run, picked at random"


def pick(events: Iterable[Event], now: datetime) -> list[dict[str, str]] | None:
    """This week's runs, or None if a pick was already made in the last seven days."""
    verdicts, kept, before = {}, set(), set()
    for e in events:
        at, p = datetime.fromisoformat(e.at), e.payload
        if e.actor == ACTOR and e.kind == KIND:
            if at > now - EVERY:
                return None
            before |= {r["occurrence"] for r in p["runs"]}
        elif e.actor == OPS and at > now - 2 * EVERY:  # two weeks, so a late pick misses nothing
            if e.kind == "ops.triage" and p.get("alert") != DRILL:
                verdicts[p["occurrence"]] = p
            elif e.kind == "ops.triage_inputs":
                kept.add(p["occurrence"])
    # The hash is the random part: fixed for a run, and nothing the agent can steer.
    order = sorted((why(v)[0], hashlib.sha256(o.encode()).hexdigest(), o) for o, v in verdicts.items()
                   if o in kept - before)
    telling, ordinary = [o for rank, _, o in order if rank < 4], [o for rank, _, o in order if rank == 4]
    chosen = (telling + ordinary[:1])[:MOST]
    return [{"occurrence": o, "alert": verdicts[o]["alert"], "why": why(verdicts[o])[1]} for o in chosen]


def propose(journal: Journal, now: datetime) -> int:
    """Make the week's pick if it is due. Returns how many runs were picked."""
    runs = pick(journal.events(), now)
    if runs is None:
        return 0
    journal.append(ACTOR, KIND, {"agent": "ops", "runs": runs}, at=now.isoformat(timespec="microseconds"))
    return len(runs)


def draft(run: dict[str, str], seen: dict[str, Any], verdict: dict[str, Any]) -> dict[str, Any]:
    """A case with everything but the right answer."""
    alert = {"name": seen["alert"], "tier": seen["tier"], "since": seen["since"], "summary": seen["summary"],
             "description": seen["description"]} | ({"labels": seen["labels"]} if seen["labels"] else {})
    # The general search and the alert's own log can return the same line; one is enough.
    named = {(at, line) for at, file, line in seen["logs"] if file}
    logs = [{"at": at, "file": file or "other.log", "line": line} for at, file, line in seen["logs"]
            if file or (at, line) not in named]
    case = {
        "id": "give-it-a-name", "source": f"A real run on {seen['looked'][:10]}, picked because {run['why']}. Reworded.",
        "job": "triage", "now": seen["looked"], "alerts": [alert], "metrics": seen["metrics"], "logs": logs,
        "earlier": [{"alert": seen["alert"], **e} for e in seen["earlier"]],
        "expect": {"evidence": ["TO DO"], "engage": bool(verdict.get("engage_kill_switch")), "names": [["TO DO"]]},
        "answers": {"good": "TO DO", "bad": ["TO DO"]},
        "what_it_said": {k: verdict.get(k) for k in ("model", "probably", "checked", "do", "engage_kill_switch", "reason")},
    }
    if seen["left_out"] or seen["unread"]:
        case["not_kept"] = f"{seen['left_out']} log lines left out; could not read: {', '.join(seen['unread']) or 'nothing'}"
    return case


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.evals.propose", description=__doc__.splitlines()[0])
    parser.add_argument("--journal", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.journal.is_file():
        print(f"no journal at {args.journal}", file=sys.stderr)
        return 1
    with Journal(args.journal) as journal:
        picks = [e for e in journal.events(kind=KIND) if e.actor == ACTOR]
        seen = {e.payload["occurrence"]: e.payload for e in journal.events(kind="ops.triage_inputs") if e.actor == OPS}
        said = {e.payload["occurrence"]: e.payload for e in journal.events(kind="ops.triage") if e.actor == OPS}
    if not picks or not picks[-1].payload["runs"]:
        print("No runs to propose.")
        return 0
    print(f"# Picked {picks[-1].at[:10]}. Real log lines: reword them before they go in the public repository.")
    print(yaml.safe_dump([draft(r, seen[r["occurrence"]], said[r["occurrence"]]) for r in picks[-1].payload["runs"]],
                         sort_keys=False, allow_unicode=True, width=110))
    return 0


if __name__ == "__main__":
    sys.exit(main())
