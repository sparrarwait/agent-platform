"""The maintenance calendar, and whether a job should wait (decision B306).

The notices job (agent_platform.host.notices) writes the file. Jobs that need the watchman or the
reporting database ask `held` before they start. Standard library only.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

PARTS = ("watchman", "database")
# Fixed places, not options, so nothing on a command line chooses what is read or written. Every job
# runs with the platform account's HOME.
CALENDAR = Path.home() / "data" / "maintenance.json"
LONGEST = timedelta(hours=24)  # a wrong date from anywhere can't hold work for longer than this


def window(start: datetime, end: datetime | None, affects: str, source: str, what: str) -> dict[str, str]:
    """One entry, its end kept between a start and a day after it."""
    if affects not in PARTS or start.tzinfo is None:
        raise ValueError("a window names a part and a time with its zone")
    end = min(end if end and end > start else start + timedelta(hours=2), start + LONGEST)
    return {"start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds"),
            "affects": affects, "source": source, "what": what[:100]}


def load(path: Path) -> list[dict[str, str]]:
    """Raises OSError or ValueError when the calendar can't be trusted."""
    try:
        windows = json.loads(path.read_text())["windows"]
        for one in windows:
            if one["affects"] not in PARTS or not all(
                    datetime.fromisoformat(one[at]).tzinfo for at in ("start", "end")):
                raise ValueError("a window the calendar shouldn't have")
    except (KeyError, TypeError) as exc:
        raise ValueError(f"not a calendar ({type(exc).__name__})") from None
    return windows


def held(path: Path | None, parts: tuple[str, ...], now: datetime, strict: bool = False) -> str:
    """Why a job that needs `parts` should wait, or "". With `strict`, an unreadable calendar holds it."""
    if path is None:
        return ""
    try:
        windows = load(path)
    except (OSError, ValueError):
        return "the maintenance calendar can't be read" if strict else ""
    for one in windows:
        start, end = (datetime.fromisoformat(one[at]) for at in ("start", "end"))
        if one["affects"] in parts and start <= now < end:
            return f"{one['affects']} maintenance until {end:%d %b %H:%M %Z}"
    return ""
