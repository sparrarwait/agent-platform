"""The journal as an agent in a container sees it: through platformd (B85, B150, B161).

It has the two methods the investment code uses, so `run_once` and `reconcile` don't know the
difference. platformd decides who wrote an event and which kinds an agent may write.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from agent_platform.agents.appliance import Appliance
from agent_platform.journal import Event, JournalError


class RemoteJournal:
    def __init__(self, appliance: Appliance, actor: str) -> None:
        self.appliance = appliance
        self.actor = actor

    def append(self, actor: str, kind: str, payload: dict[str, Any]) -> Event:
        if actor != self.actor:
            raise JournalError(f"{self.actor} cannot write as {actor}")
        seq = self.appliance.record(kind, payload)
        # platformd sets the event's real time and hashes; nothing here needs them.
        return Event(seq, datetime.now(UTC).isoformat(timespec="microseconds"), actor, kind, payload, "", "")

    def events(self, *, since: int = 0, kind: str | None = None) -> Iterator[Event]:
        """Every matching event, oldest first, a page at a time. Never a silently shortened list."""
        while True:
            page, left_out = self.appliance.events_after(since, kind)
            for e in page:
                if e["seq"] <= since:
                    raise JournalError("the journal answered out of order")
                since = e["seq"]
                yield Event(e["seq"], e["at"], e["actor"], e["kind"], e["payload"], "", "")
            if not left_out:
                return
            if not page:
                raise JournalError("the journal left events out and gave none")
