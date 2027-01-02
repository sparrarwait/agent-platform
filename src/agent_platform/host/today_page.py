"""Writes what the app's Today screen shows (decision B380).

launchd starts this every minute. It reads the kill switch, the journal and Prometheus on the Mac,
and writes one small file. The page's container can read that file and nothing it came from, and
nothing comes back this way. No model picks or words anything: every line is written here.

A figure that can't be read is left out as null, and the page says it is unknown.

    python -m agent_platform.host.today_page --journal journal.db --killswitch data.json --out status.json
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import sys
import tempfile
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform.appliance import killswitch
from agent_platform.host import chaos, reports, runs, suggestions
from agent_platform.journal import Event, Journal

UK = ZoneInfo("Europe/London")
MOST_MAP = 5_000_000  # bytes
REPORTS_EVERY = 3600  # seconds
PROMETHEUS = ("127.0.0.1", 9090)  # published on the Mac only
AGENT, SYSTEM = "spiffe://platform/agent/", "spiffe://platform/system/"
FIGURES = {
    "claude": "sum(platform:claude_spend_usd:30d)",
    "backup": "max(platform_backup_last_success_timestamp_seconds)",
    "fix_due": 'min(platform_patching_due_timestamp_seconds{severity=~"critical|high"})',
}
# What happened, by the kind of journal entry: who may have written it, and the line shown.
EVENTS: dict[str, tuple[str, str]] = {
    "news.digest": (AGENT + "news", "Weekly reading digest written"),
    "reconcile.clean": ("", "Trading 212 practice check matched"),
    "reconcile.halted": ("", "Trading 212 practice check stopped. Look at it"),
    "paper.day": (SYSTEM + "paper", "Simulated portfolios updated"),
    "patching.check": (SYSTEM + "patching", "Nightly check for known flaws ran"),
    "infrastructure.check": (SYSTEM + "infrastructure", "Daily check of Oracle and Azure ran"),
    "maintenance.notices": (SYSTEM + "notices", "Checked for Oracle maintenance notices"),
    "mailgate.sent": (AGENT + "mailgate", "An email you approved was sent"),
    "mailgate.failed": (AGENT + "mailgate", "An email failed to send. Look at it"),
}


def ask(path: str) -> Any:
    connection = http.client.HTTPConnection(*PROMETHEUS, timeout=5)
    try:
        connection.request("GET", path)
        answer = connection.getresponse()
        if answer.status != 200:
            raise OSError(f"Prometheus said {answer.status}")
        data = json.loads(answer.read(2_000_000))
    finally:
        connection.close()
    if data["status"] != "success":
        raise ValueError("Prometheus refused the question")
    return data["data"]


def figure(query: str, fetch: Callable[[str], Any]) -> float | None:
    try:
        found = fetch("/api/v1/query?" + urllib.parse.urlencode({"query": query}))["result"]
        value = float(found[0]["value"][1])
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError):
        return None
    return value if math.isfinite(value) else None


def alerts(fetch: Callable[[str], Any]) -> list[str] | None:
    """The names of what is firing, from our own rules. None: couldn't ask, which isn't the same as none."""
    try:
        firing = {a["labels"]["alertname"] for a in fetch("/api/v1/alerts")["alerts"] if a["state"] == "firing"}
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return None
    firing.discard("Watchdog")  # always firing, to prove alerting works (B142)
    return sorted(name for name in firing if re.fullmatch(r"[A-Za-z0-9_]{1,80}", name))


def _line(event: Event, words: str) -> str:
    if event.kind == chaos.RUN:
        verdict = chaos.judge(event)
        if verdict.got_through:
            return "Nightly attack test: something got through. Look at it"
        return "Nightly attack test: everything was refused" if verdict.complete else "Nightly attack test: no clear answer"
    return words


def events(journal: Journal, now: datetime) -> list[dict[str, Any]]:
    """Today in the UK, newest first, each line once with how many times it happened."""
    today = now.astimezone(UK).date()
    seen: dict[str, dict[str, Any]] = {}
    for kind, (actor, words) in {**EVENTS, chaos.RUN: (chaos.CHAOS, "")}.items():
        for event in journal.events(kind=kind):
            at = datetime.fromisoformat(event.at)
            if at.astimezone(UK).date() != today or not event.actor.startswith(actor or "spiffe://platform/"):
                continue
            if actor and event.actor != actor:
                continue
            line = _line(event, words)
            held = seen.setdefault(line, {"at": event.at, "words": line, "times": 0})
            held["times"] += 1
            held["at"] = max(held["at"], event.at)
    return sorted(seen.values(), key=lambda e: e["at"], reverse=True)


def digest(journal: Path, now: datetime) -> dict[str, str] | None:
    """The ops agent's newest daily digest, if it is from the last day and a half."""
    try:
        with Journal(journal) as held:
            mine = [e for e in held.events(kind="ops.digest") if e.actor == AGENT + "ops"]
    except Exception:  # noqa: BLE001 (the kill switch must still be written)
        return None
    if not mine or not isinstance(mine[-1].payload.get("text"), str):
        return None
    at = datetime.fromisoformat(mine[-1].at)
    if (now - at).total_seconds() > 36 * 3600:
        return None
    return {"at": mine[-1].at, "text": mine[-1].payload["text"][:4000]}


def report(journal: Path, facts: Path, path: Path, now: datetime) -> None:
    """The reports (B382), once an hour: they read the whole journal and ask for a fortnight of figures."""
    if path.exists() and now.timestamp() - path.stat().st_mtime < REPORTS_EVERY:
        return
    try:
        held = json.loads(facts.read_text()) if facts.exists() else None
        try:
            from agent_platform.reporting import facts as nightly  # it needs the backup's code, only here

            daily = nightly.daily(nightly.prometheus, now)
        except Exception as exc:  # noqa: BLE001 (the rest of the reports are still worth having)
            print(f"couldn't read the figures: {type(exc).__name__}", file=sys.stderr)
            daily = None
        with Journal(journal) as opened:
            made = reports.build(opened, held, daily, now)
    except Exception as exc:  # noqa: BLE001 (the last file stays)
        print(f"couldn't build the reports: {type(exc).__name__}", file=sys.stderr)
        return
    put(made, path)


def status(switch: Path, journal: Path, now: datetime, fetch: Callable[[str], Any] = ask) -> dict[str, Any]:
    try:
        with Journal(journal) as held:
            happened: list[dict[str, Any]] | None = events(held, now)
    except Exception as exc:  # noqa: BLE001 (the kill switch must still be written)
        print(f"couldn't read the journal: {type(exc).__name__}", file=sys.stderr)
        happened = None
    return {"written": now.isoformat(timespec="seconds"),
            # The switch's own rule: anything but a plain "off" counts as on.
            "kill": "on" if killswitch.is_engaged(switch) else "off",
            "alerts": alerts(fetch), **{name: figure(query, fetch) for name, query in FIGURES.items()},
            "events": happened, "digest": digest(journal, now)}


def copy(made: Path | None, to: Path) -> None:
    """A scout's finished map, put where the app can read it. Only when it has changed."""
    try:
        if made is None or made.stat().st_size > MOST_MAP:
            return
        page = made.read_bytes()
        if to.exists() and to.read_bytes() == page:
            return
        handle, temporary = tempfile.mkstemp(dir=to.parent, prefix=".map-")
        with os.fdopen(handle, "wb") as file:
            file.write(page)
        os.replace(temporary, to)
    except OSError as exc:
        print(f"couldn't copy a map: {type(exc).__name__}", file=sys.stderr)


def scouts(journal: Path, path: Path) -> None:
    """What the scouts suggest (B385). If the journal can't be read, the last file stays."""
    try:
        with Journal(journal) as held:
            found = suggestions.gather(held)
    except Exception as exc:  # noqa: BLE001 (the Today screen's own file is already written)
        print(f"couldn't gather suggestions: {type(exc).__name__}", file=sys.stderr)
        return
    put(found, path)


def put(found: Any, path: Path) -> None:
    """Written whole or not at all, so the page never reads half a file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".status-")
    with os.fdopen(handle, "w") as file:
        json.dump(found, file)
    os.replace(temporary, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.today_page", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--killswitch", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--facts", type=Path, help="what the install read from the repository")
    parser.add_argument("--field-map", type=Path)
    parser.add_argument("--model-map", type=Path)
    args = parser.parse_args(argv)
    put(status(args.killswitch, args.journal, datetime.now(UTC)), args.out)
    scouts(args.journal, args.out.with_name("suggestions.json"))
    if args.facts:
        report(args.journal, args.facts, args.out.with_name("reports.json"), datetime.now(UTC))
    for made, name in ((args.field_map, "field-map.html"), (args.model_map, "model-map.html")):
        copy(made, args.out.with_name(name))
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("today-page", main))
