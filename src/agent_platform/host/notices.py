"""What is Oracle planning, and what changed there? (B306)

launchd runs this every hour as the platform account. It asks Oracle, with the Mac's own identity and
no model, for planned maintenance of the watchman and the database, announcements, and the changes in
the audit log. It writes the maintenance calendar (agent_platform.maintenance), which jobs read before
they start. What the owner should see goes to the daily digest, never to Telegram.

A source that can't be read keeps its last answer, so a window already known still holds.

    python -m agent_platform.host.notices --oci ... --oci-config ... --compartment ... --tenancy ...
        --journal ... --textfile-dir ...
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from agent_platform import maintenance
from agent_platform.host import runs, textfile
from agent_platform.host.infrastructure import Oracle
from agent_platform.host.patching import CheckError, attempt
from agent_platform.journal import Journal

ACTOR = "spiffe://platform/system/notices"
# The installer puts it beside the code, as it is in the repository.
MANUAL = Path(__file__).resolve().parents[3] / "config" / "maintenance.yaml"
KIND = "maintenance.notices"
FILE = "notices.prom"
SOURCES = ("machine", "database", "announcements", "changes")
LOOK_BACK = timedelta(hours=24)
AHEAD = timedelta(days=45)  # how far ahead an announcement is worth a line
MOST = 15  # lines for the digest, so a busy day can't flood it


def words(text: Any) -> str:
    """Text that someone else wrote, cut to plain words on one line."""
    return re.sub(r"[^A-Za-z0-9 .,:()/_-]+", " ", str(text)).strip()[:90] or "unnamed"


def when(value: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def items(answer: Any) -> list[dict[str, Any]]:
    return answer.get("items", []) if isinstance(answer, dict) else answer


def machine(oracle: Oracle, compartment: str, now: datetime) -> list[dict[str, str]]:
    out = []
    for item in items(oracle.ask("compute", "instance-maintenance-event", "list",
                                 "--compartment-id", compartment, "--all")):
        if item.get("lifecycle-state") not in ("SCHEDULED", "QUEUED", "STARTED", "PROCESSING"):
            continue
        start = when(item.get("time-window-start")) or when(item.get("time-hard-due-date"))
        if start:
            out.append(maintenance.window(start, None, "watchman", "oracle",
                                          f"machine maintenance: {words(item.get('instance-action'))}"))
    return out


def database(oracle: Oracle, compartment: str, now: datetime) -> list[dict[str, str]]:
    out = []
    for item in items(oracle.ask("db", "autonomous-database", "list", "--compartment-id", compartment, "--all")):
        start, end = when(item.get("time-maintenance-begin")), when(item.get("time-maintenance-end"))
        if start and (end or start) >= now - LOOK_BACK:
            out.append(maintenance.window(start, end, "database", "oracle", "database maintenance"))
    return out


def announcements(oracle: Oracle, tenancy: str, now: datetime) -> list[str]:
    out = []
    for item in items(oracle.ask("announce", "announcements", "list", "--compartment-id", tenancy,
                                 "--lifecycle-state", "ACTIVE", "--all")):
        at = when(item.get("time-one-value"))
        if at and at > now + AHEAD:
            continue
        out.append(f"{at:%d %b}: {words(item.get('summary'))}" if at else words(item.get("summary")))
    return sorted(set(out))


def changes(oracle: Oracle, compartments: tuple[str, ...], since: datetime, now: datetime) -> list[str]:
    """Who changed what. Looking is left out: only calls that alter something."""
    found: Counter[str] = Counter()
    for compartment in compartments:
        for event in items(oracle.ask("audit", "event", "list", "--compartment-id", compartment,
                                      "--start-time", since.isoformat(timespec="seconds"),
                                      "--end-time", now.isoformat(timespec="seconds"), "--all")):
            data = event.get("data") or {}
            if str((data.get("request") or {}).get("action", "")).upper() not in ("POST", "PUT", "PATCH", "DELETE"):
                continue
            who = (data.get("identity") or {}).get("principal-name")
            found[f"{words(data.get('event-name'))} by {words(who)}"] += 1
    return [f"{n} x {what}" if n > 1 else what for what, n in found.most_common()]


def by_hand() -> list[dict[str, str]]:
    """Windows the owner added to config/maintenance.yaml."""
    out = []
    for one in (yaml.safe_load(MANUAL.read_text()) or {}).get("windows") or []:
        start, end = when(one["start"]), when(one["end"])
        if not start or not end:
            raise ValueError("a window by hand needs a start and an end")
        out.append(maintenance.window(start, end, one["affects"], "owner", words(one["why"])))
    return out


def summarise(results: dict[str, Any], before: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The journal's entry. A source that couldn't be read keeps what was last known."""
    checked, found = dict(before.get("checked", {})), dict(before.get("found", {}))
    unchecked = {}
    for source, result in results.items():
        if isinstance(result, str):
            unchecked[source] = result
            continue
        checked[source] = now.isoformat(timespec="seconds")
        if source == "changes":  # the last day's, not only the last hour's
            old = [[at, what] for at, what in found.get(source, []) if datetime.fromisoformat(at) > now - LOOK_BACK]
            found[source] = old + [[checked[source], what] for what in result]
        else:
            found[source] = result
    return {"checked": checked, "unchecked": unchecked, "found": found}


def calendar(entry: dict[str, Any], manual: list[dict[str, str]], now: datetime) -> list[dict[str, str]]:
    every = [*entry["found"].get("machine", []), *entry["found"].get("database", []), *manual]
    return sorted((w for w in every if datetime.fromisoformat(w["end"]) > now), key=lambda w: w["start"])


def write_calendar(windows: list[dict[str, str]], now: datetime) -> None:
    """Whole or not at all, because a job may be reading it."""
    path = maintenance.CALENDAR
    spare = path.with_suffix(".new")
    spare.write_text(json.dumps({"written": now.isoformat(timespec="seconds"), "windows": windows}, indent=1))
    spare.chmod(0o600)  # every job that reads it runs as the same account
    os.replace(spare, path)


def gauges(entry: dict[str, Any], windows: list[dict[str, str]]) -> list[textfile.Gauge]:
    out = [textfile.Gauge("platform_notices_checked_timestamp_seconds", "When a source was last read.",
                          datetime.fromisoformat(entry["checked"][s]).timestamp() if s in entry["checked"] else 0.0,
                          {"source": s}) for s in SOURCES]
    lines = [(f"planned {w['affects']}", f"{datetime.fromisoformat(w['start']):%d %b %H:%M %Z}: {w['what']}")
             for w in windows]
    lines += [("announcement", what) for what in entry["found"].get("announcements", [])]
    lines += [("change", what) for what in dict.fromkeys(w for _, w in entry["found"].get("changes", []))]
    out += [textfile.Gauge("platform_oracle_notice", "Something Oracle says, for the digest.", 1.0,
                           {"kind": kind, "what": what[:128]}) for kind, what in dict.fromkeys(lines[:MOST])]
    for number, one in enumerate(windows):
        labels = {"affects": one["affects"], "number": str(number)}
        for edge in ("start", "end"):
            out.append(textfile.Gauge(f"platform_maintenance_{edge}_timestamp_seconds", f"A window's {edge}.",
                                      datetime.fromisoformat(one[edge]).timestamp(), labels))
    return sorted(out, key=lambda g: g.name)  # each metric's samples together


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.notices", description=__doc__.splitlines()[0])
    for name in ("journal", "textfile-dir"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--oci", default="")
    parser.add_argument("--oci-config", default="")
    parser.add_argument("--compartment", default="")
    parser.add_argument("--tenancy", default="")
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    print(f"Oracle notices, {now.isoformat(timespec='seconds')}", flush=True)
    oracle = Oracle(args.oci, args.oci_config) if args.compartment and args.tenancy else None
    with Journal(args.journal) as journal:
        last = None
        for last in journal.events(kind=KIND):
            pass
        before = last.payload if last else {}
        since = max(when(before.get("checked", {}).get("changes")) or now - LOOK_BACK, now - LOOK_BACK)

        def ask(source: str) -> Any:
            if oracle is None:
                raise CheckError("not set up yet: the next install looks up which compartment to ask about")
            return {"machine": lambda: machine(oracle, args.compartment, now),
                    "database": lambda: database(oracle, args.compartment, now),
                    "announcements": lambda: announcements(oracle, args.tenancy, now),
                    "changes": lambda: changes(oracle, (args.tenancy, args.compartment), since, now)}[source]()

        entry = summarise({s: attempt(s, lambda s=s: ask(s)) for s in SOURCES}, before, now)
        journal.append(ACTOR, KIND, entry)
    try:
        manual = by_hand()
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        manual, entry["unchecked"]["by hand"] = [], f"config/maintenance.yaml can't be read ({type(exc).__name__})"
    windows = calendar(entry, manual, now)
    write_calendar(windows, now)
    textfile.write(args.textfile_dir, FILE, gauges(entry, windows))
    for source in SOURCES:
        print(f"FAIL  {source}: {entry['unchecked'][source]}" if source in entry["unchecked"] else f"ok    {source}")
    if "by hand" in entry["unchecked"]:
        print(f"FAIL  {entry['unchecked']['by hand']}")
    print(f"ok    calendar: {len(windows)} windows ahead", flush=True)
    return 1 if entry["unchecked"] else 0


if __name__ == "__main__":
    sys.exit(runs.measured("notices", main))
