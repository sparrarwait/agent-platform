"""The app's area pages (decision B380): what each domain's file says, and its part of the roadmap as it is now.

The installer writes the first from config/domains/. The roadmap is read each time somebody looks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class Areas:
    def __init__(self, path: Path, roadmap: Any) -> None:
        self.roadmap = roadmap
        self.held: list[dict[str, Any]] = json.loads(path.read_text()) if path.exists() else []

    def view(self) -> dict[str, Any]:
        now = self.roadmap.view()
        aside = {*now["parked"], *now["dropped"]}
        made = []
        for area in self.held:
            mine = [n for n in now["order"] if now["epic_of"][n] == area["id"] and n not in aside]
            planned = [now["items"][n] for n in mine if "done" not in now["items"][n]]
            done = sum(1 for n in now["done"] if now["epic_of"].get(n) == area["id"])
            made.append({**area, "done": done, "planned": [
                {"name": i["name"], "what": i.get("what", ""), "id": i["id"],
                 "state": "Partly built" if i.get("partly") else i.get("state", "Not started")} for i in planned]})
        return {"areas": made}
