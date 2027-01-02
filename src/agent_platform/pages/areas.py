"""The app's area pages (decision B380): what each domain's file says, and its part of the roadmap as it is now.

The installer writes the first from config/domains/. The roadmap is read each time somebody looks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class Areas:
    def __init__(self, path: Path, roadmap: Any, suggestions: Any = None) -> None:
        self.roadmap, self.suggestions = roadmap, suggestions
        self.held: list[dict[str, Any]] = json.loads(path.read_text()) if path.exists() else []

    def view(self) -> dict[str, Any]:
        now = self.roadmap.view()
        aside = {*now["parked"], *now["dropped"]}
        made = []
        placed = self.placed()
        for area in self.held:
            mine = [n for n in now["order"] if now["epic_of"][n] == area["id"] and n not in aside]
            planned = [now["items"][n] for n in mine if "done" not in now["items"][n]]
            done = sum(1 for n in now["done"] if now["epic_of"].get(n) == area["id"])
            made.append({**{k: v for k, v in area.items() if k != "decisions"}, "done": done,
                         "suggestions": [s for where, s in placed if where == area["id"]], "planned": [
                {"name": i["name"], "what": i.get("what", ""), "id": i["id"],
                 "state": "Partly built" if i.get("partly") else i.get("state", "Not started")} for i in planned]})
        return {"areas": made}

    def placed(self) -> list[tuple[str, dict[str, str]]]:
        """Each waiting suggestion and its area: the one that holds the decision it is about, or else its scout's."""
        if self.suggestions is None:
            return []
        of_decision = {d: a["id"] for a in self.held for d in a.get("decisions", [])}
        of_scout = {s["agent"]: (a["id"], s["name"]) for a in self.held for s in a["scouts"]}
        return [(of_decision.get(s["decision"], of_scout[s["agent"]][0]), {**s, "scout": of_scout[s["agent"]][1]})
                for s in self.suggestions.waiting() if s["agent"] in of_scout]

    def decide(self, asked: dict[str, Any]) -> dict[str, str]:
        return self.suggestions.decide(asked, {s["id"]: where for where, s in self.placed()})
