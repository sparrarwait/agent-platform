"""The scouts' suggestions in the app (decision B385): what is waiting, and what Chris does with one.

The page sends back only which one was picked and what to do. The words put on the roadmap are the ones
the Mac already holds, copied as plain text.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from agent_platform.pages.roadmap import (
    MOST_NAME,
    MOST_WHAT,
    Refused,
    Roadmap,
    Stale,
    keep,
)

SAYS = ("explore", "not-now")
MOST_KEPT = 2000


class Suggestions:
    def __init__(self, path: Path, state: Path, roadmap: Roadmap) -> None:
        self.path, self.state, self.roadmap, self.lock = path, state, roadmap, threading.Lock()

    def _held(self) -> list[dict[str, str]]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return []

    def _done(self) -> dict[str, str]:
        return json.loads(self.state.read_text()) if self.state.exists() else {}

    def waiting(self) -> list[dict[str, str]]:
        done = self._done()
        return [s for s in self._held() if s["id"] not in done]

    def decide(self, asked: dict[str, Any], areas: dict[str, str]) -> dict[str, str]:
        """`areas` says which area each waiting suggestion is shown in."""
        if set(asked) != {"id", "say"} or asked["say"] not in SAYS or not isinstance(asked["id"], str):
            raise Refused("That isn't a choice this page knows")
        with self.lock:
            found = next((s for s in self.waiting() if s["id"] == asked["id"]), None)
            if found is None or found["id"] not in areas:
                raise Refused("That suggestion isn't waiting any more")
            said = "Hidden"
            if asked["say"] == "explore":
                self._add(found, areas[found["id"]])
                said = "Added to your roadmap"
            done = {**self._done(), found["id"]: asked["say"]}
            keep(self.state, json.dumps(dict(list(done.items())[-MOST_KEPT:])))
        return {"said": said}

    def _add(self, found: dict[str, str], area: str) -> None:
        source = f"\nFrom {found['source']}, {found['date']}. {found['url']}"[:MOST_WHAT // 2]
        change = {"do": "add", "name": found["title"][:MOST_NAME], "what": found["why"][:MOST_WHAT - len(source)] + source,
                  "kind": "new", "before": None, "epic": area}
        try:
            self.roadmap.change({**change, "rev": self.roadmap.view()["rev"]})
        except Stale:  # the roadmap moved between the two lines; once more is enough
            self.roadmap.change({**change, "rev": self.roadmap.view()["rev"]})
