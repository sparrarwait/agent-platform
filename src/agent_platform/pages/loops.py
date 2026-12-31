"""The app's loops page: every measure, whether its loop is closed, and what happened lately (decision B422).

It reads the one file the Mac's daily loop check writes. A file that is missing or more than three days
old reads as unknown, never as fine.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

UK = ZoneInfo("Europe/London")
OLD_AFTER = 3 * 86400  # seconds. The check runs daily, and its own alert allows three days.
LATE = 7  # days below its bar before a measure counts as not acted on, as the alert has it
STATES = {"closed": "Closed", "half": "Half", "open": "Open"}


def _day(day: date) -> str:
    return f"{day.day} {day:%B}"


class Loops:
    def __init__(self, path: Path, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.path, self.now = path, now

    def _read(self) -> tuple[dict[str, Any], datetime] | None:
        try:
            found = json.loads(self.path.read_text())
            written = datetime.fromisoformat(found["written"])
            found["measures"][0]["id"], found["recovered"]  # noqa: B018 (the shape is checked by reading it)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None
        return (found, written) if -60 <= (self.now() - written).total_seconds() <= OLD_AFTER else None

    def late(self) -> list[str] | None:
        """What has been below its bar for a week or more. None: no fresh check to go by."""
        read = self._read()
        if read is None:
            return None
        found, _ = read
        today = self.now().astimezone(UK).date()
        return [m["what"] for m in found["measures"] if "below" in m and (today - date.fromisoformat(m["below"])).days >= LATE]

    def card(self) -> dict[str, str]:
        late = self.late()
        if late is None:
            return {"title": "Improvement loops", "value": "Unknown", "note": "No check in the last three days", "tone": "warn", "go": "/loops"}
        if not late:
            return {"title": "Improvement loops", "value": "Acted on", "note": "Nothing below its bar for a week", "tone": "plain", "go": "/loops"}
        more = f", and {len(late) - 2} more" if len(late) > 2 else ""
        return {"title": "Improvement loops", "value": f"{len(late)} overdue", "note": "A week without a fix: " + ", ".join(late[:2]) + more,
                "tone": "warn", "go": "/loops"}

    def view(self) -> dict[str, Any]:
        read = self._read()
        if read is None:
            return {"fresh": False}
        found, written = read
        today = self.now().astimezone(UK).date()

        def days(since: str) -> int:
            return (today - date.fromisoformat(since)).days

        measures = found["measures"]
        rows = [{"what": m["what"], "protects": m["protects"], "runs": m["runs"], "bar": m["bar"],
                 "state": "Half, yours to decide" if m.get("waits") == "you" else STATES.get(m["loop"], "Unknown")}
                for m in measures]
        return {
            "fresh": True, "as_of": f"{_day(written.astimezone(UK).date())}", "period": found["period"],
            "counts": {name: sum(m["loop"] == state for m in measures) for state, name in STATES.items()},
            "below": [{"what": m["what"], "days": days(m["below"]), "late": days(m["below"]) >= LATE} for m in measures if "below" in m],
            "missing": [{"what": m["what"], "days": days(m["missing"])} for m in measures if "missing" in m],
            "recovered": [{"what": f["what"], "on": _day(date.fromisoformat(f["on"])), "days": f["days"]} for f in found["recovered"]],
            "yours": [m["what"] for m in measures if m.get("waits") == "you"],
            "measures": rows,
        }
