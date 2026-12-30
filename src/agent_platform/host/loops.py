"""The loop check: are the platform's measures being acted on? (decision B422)

Each domain's file in config/domains/ lists what it measures and what closes the loop on it. Once a day
this reads those lists and asks Prometheus three things of each: has its alert fired in the last day, is
its figure still arriving, and is it still without a loop. It keeps how many days in a row each has been
so, which is what shows that nobody is acting. It uses no model and changes nothing.

    python -m agent_platform.host.loops --root R --journal J --textfile-dir T
    python -m agent_platform.host.loops --root R                              # look, record nothing
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

from agent_platform.host import runs, textfile
from agent_platform.host.telemetry_day import PROMETHEUS, Ask, DayError, asker
from agent_platform.journal import Journal, JournalError

ACTOR = "spiffe://platform/system/loops"
KIND = "loops.checked"
FIRED = 'max by (alertname) (max_over_time(ALERTS{alertstate="firing"}[1d]))'
FOUND = ("below", "missing", "open")


def register(root: Path) -> list[dict[str, Any]]:
    """Every measure in every domain's file."""
    files = sorted((root / "config/domains").glob("*.yaml"))
    held = [m for f in files for m in yaml.safe_load(f.read_text()).get("measures", [])]
    if not held:
        raise DayError(f"no measures found under {root}/config/domains")
    return held


def look(measures: Sequence[Mapping[str, Any]], prometheus: Ask, now: datetime) -> dict[str, list[str]]:
    """Which measures are below their bar, not arriving, or without a whole loop, today."""
    fired = {labels.get("alertname") for labels, _ in prometheus(FIRED, now)}
    return {
        "below": [m["id"] for m in measures if fired & set(m.get("alerts", []))],
        "missing": [m["id"] for m in measures if "arrives" in m and not prometheus(m["arrives"], now)],
        "open": [m["id"] for m in measures if m["loop"] != "closed"],
    }


def since(found: Mapping[str, Sequence[str]], last: Mapping[str, Any], today: date) -> dict[str, dict[str, str]]:
    """The day each began. One that was in the last check keeps its day, so a night with the Mac off
    doesn't start the count again."""
    return {kind: {m: last.get(kind, {}).get(m, today.isoformat()) for m in found[kind]} for kind in FOUND}


def gauges(measures: Sequence[Mapping[str, Any]], began: Mapping[str, Mapping[str, str]], now: datetime) -> list[textfile.Gauge]:
    what = {m["id"]: m["what"][:textfile.MAX_LABEL_VALUE] for m in measures}
    made = [textfile.Gauge("platform_loop_state", "Each measure and whether its loop is closed.", 1,
                           {"measure": m["id"], "what": what[m["id"]], "state": m["loop"]}) for m in measures]
    for kind in FOUND:
        made += [textfile.Gauge(f"platform_loop_days_{kind}", f"Days in a row a measure has been {kind}.",
                                (now.date() - date.fromisoformat(first)).days, {"measure": m, "what": what[m]})
                 for m, first in sorted(began[kind].items())]
    made.append(textfile.Gauge("platform_loop_check_last_success_timestamp_seconds", "The last check of the loops.",
                               now.timestamp()))
    return made


def main(argv: list[str] | None = None, prometheus: Ask | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.loops", description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, required=True, help="the deployed copy of the repository")
    parser.add_argument("--journal", type=Path, help="record the check here")
    parser.add_argument("--textfile-dir", type=Path, help="leave the figures here for Prometheus")
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    at = now.isoformat(timespec="seconds")
    try:
        measures = register(args.root)
        found = look(measures, prometheus or asker(PROMETHEUS), now)
        if args.journal:
            with Journal(args.journal) as journal:
                earlier = [e.payload for e in journal.events(kind=KIND)]
                began = since(found, earlier[-1] if earlier else {}, now.date())
                journal.append(ACTOR, KIND, {"measures": len(measures), **began})
        else:
            began = since(found, {}, now.date())
        if args.textfile_dir:
            textfile.write(args.textfile_dir, "loops.prom", gauges(measures, began, now))
    except (DayError, JournalError, OSError, KeyError, ValueError, yaml.YAMLError) as exc:
        print(f"{at} FAIL  not checked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"{at} PASS  checked {len(measures)} measures: " + ", ".join(f"{len(found[k])} {k}" for k in FOUND))
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("loops", main))
