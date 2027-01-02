"""The Today screen's words, from the file the Mac writes (decision B380).

Code picks every line. A file that is old or missing reads as Unknown, never as fine.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

UK = ZoneInfo("Europe/London")
OLD_AFTER = 300  # seconds. The job writes every minute.
BACKUP_LATE = 36 * 3600  # the same as the alert's


def _day(at: datetime) -> str:
    return f"{at:%A} {at.day} {at:%B}"


def _words(name: str) -> str:
    """An alert's name as words: MemoryPressure reads "Memory pressure"."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").capitalize()


class Today:
    def __init__(self, path: Path, waiting: Callable[[], int], now: Callable[[], datetime] = lambda: datetime.now(UTC),
                 loops: Callable[[], dict[str, str]] | None = None,
                 suggested: Callable[[], int] = lambda: 0) -> None:
        self.path, self.waiting, self.now, self.loops, self.suggested = path, waiting, now, loops, suggested

    def _read(self, now: datetime) -> tuple[dict[str, Any], datetime | None]:
        try:
            found = json.loads(self.path.read_text())
            written = datetime.fromisoformat(found["written"])
            age = (now - written).total_seconds()
        except (OSError, ValueError, KeyError, TypeError):
            return {}, None
        return (found, written) if -60 <= age <= OLD_AFTER else ({}, written)

    def view(self) -> dict[str, Any]:
        now = self.now()
        found, written = self._read(now)
        emails, ideas = self.waiting(), self.suggested()
        waiting = emails + ideas
        cards = [self._kill(found.get("kill")), self._alerts(found.get("alerts")), self._waiting(emails, ideas),
                 self._claude(found.get("claude")), self._fix(found.get("fix_due"), now, bool(found)),
                 self._backup(found.get("backup"), now)]
        if self.loops:
            cards.append(self.loops())
        events = found.get("events")
        lines = []
        for event in events or []:
            at = datetime.fromisoformat(event["at"]).astimezone(UK)
            times = f" ({event['times']} times)" if event["times"] > 1 else ""
            lines.append({"time": f"{at:%H:%M}", "words": event["words"] + times})
        read = None if written is None else written.astimezone(UK)
        return {"day": _day(now.astimezone(UK)), "cards": cards, "events": lines, "events_known": events is not None,
                "waiting": waiting, "fresh": bool(found), "digest": self._digest(found.get("digest")),
                "age": int((now - written).total_seconds()) if found and written else None,
                "as_of": None if read is None else f"{read:%H:%M}" if found else f"{read:%H:%M} on {_day(read)}"}

    @staticmethod
    def _digest(held: Any) -> dict[str, str] | None:
        if not isinstance(held, dict):
            return None
        at = datetime.fromisoformat(held["at"]).astimezone(UK)
        return {"written": f"{at:%H:%M} on {_day(at)}", "text": held["text"]}

    @staticmethod
    def _waiting(emails: int, ideas: int) -> dict[str, str]:
        """One count (B385). An email can't wait as long as an idea, so it is where the card leads."""
        said = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((emails, "email"), (ideas, "suggestion")) if n]
        return {"title": "Waiting for you", "value": str(emails + ideas) if said else "Nothing",
                "note": " and ".join(said) or "No emails or scout suggestions", "tone": "warn" if emails else "plain",
                "go": "/mail" if emails or not ideas else "/#areas"}

    @staticmethod
    def _kill(kill: Any) -> dict[str, str]:
        value, note, tone = {
            "off": ("Off", "Agents can run. Changed only at the Mac.", "ok"),
            "on": ("ON: all stopped", "Every agent request is refused.", "stop"),
        }.get(kill, ("Unknown", "No fresh reading from the Mac. Treat it as on.", "warn"))
        return {"title": "Kill switch", "value": value, "note": note, "tone": tone}

    @staticmethod
    def _alerts(names: Any) -> dict[str, str]:
        if not isinstance(names, list):
            return {"title": "Alerts", "value": "Unknown", "note": "Couldn't ask the Mac's monitoring", "tone": "warn"}
        if not names:
            return {"title": "Alerts", "value": "None", "note": "Nothing is firing", "tone": "ok"}
        more = f", and {len(names) - 3} more" if len(names) > 3 else ""
        return {"title": "Alerts", "value": f"{len(names)} firing", "note": ", ".join(map(_words, names[:3])) + more, "tone": "stop"}

    @staticmethod
    def _claude(spent: Any) -> dict[str, str]:
        if not isinstance(spent, (int, float)):
            return {"title": "Claude, last 30 days", "value": "Unknown", "note": "No figure to show", "tone": "plain"}
        # 3.75 is where the daily digest starts to say so (B99).
        return {"title": "Claude, last 30 days", "value": f"${spent:.2f}", "note": "The platform's own use",
                "tone": "warn" if spent >= 3.75 else "plain"}

    @staticmethod
    def _fix(due: Any, now: datetime, fresh: bool) -> dict[str, str]:
        if not isinstance(due, (int, float)):
            value, note = ("None due", "No serious flaw with a deadline") if fresh else ("Unknown", "No fresh reading")
            return {"title": "Security fixes", "value": value, "note": note, "tone": "plain"}
        days = int((due - now.timestamp()) // 86400)
        value = "Overdue" if days < 0 else "Due today" if days == 0 else f"Due in {days} day{'' if days == 1 else 's'}"
        return {"title": "Security fixes", "value": value, "note": "Needs an install at the Mac", "tone": "stop" if days < 0 else "warn"}

    @staticmethod
    def _backup(at: Any, now: datetime) -> dict[str, str]:
        if not isinstance(at, (int, float)):
            return {"title": "Last backup", "value": "Unknown", "note": "No figure to show", "tone": "warn"}
        when = datetime.fromtimestamp(at, UK)
        late = now.timestamp() - at > BACKUP_LATE
        return {"title": "Last backup", "value": f"{when:%H:%M}", "note": _day(when), "tone": "warn" if late else "plain"}
