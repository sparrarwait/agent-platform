"""What the mail page shows, and the one thing it can do: record your yes or no (decision B347).

It reads drafts it can't change, and writes a decision that names the exact draft by its
fingerprint. It holds no sign-in and has no way out, so it can't send anything itself.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from agent_platform.pages.roadmap import Refused, keep

MOST_DRAFTS, MOST_BYTES = 50, 100_000
SHOWN = ("id", "type", "to", "subject", "body", "at")


class Mail:
    def __init__(self, outbox: Path, decisions: Path) -> None:
        self.outbox, self.decisions = outbox, decisions

    def _read(self, path: Path) -> tuple[dict[str, str], str] | None:
        try:
            if path.stat().st_size > MOST_BYTES:
                return None
            raw = path.read_bytes()
            draft = json.loads(raw)
            if draft["id"] != path.stem or not all(isinstance(draft[k], str) for k in SHOWN):
                return None
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return None
        return {k: draft[k] for k in SHOWN}, hashlib.sha256(raw).hexdigest()

    def view(self) -> dict[str, Any]:
        try:
            status = json.loads((self.outbox / "status.json").read_text())
        except (OSError, ValueError):
            status = {}
        folder = self.outbox / "drafts"
        waiting = []
        for path in sorted(folder.glob("*.json"))[:MOST_DRAFTS] if folder.is_dir() else []:
            if found := self._read(path):
                draft, sha = found
                waiting.append({**draft, "sha256": sha, "approved": (self.decisions / path.name).exists()})
        return {"ready": status.get("ready") is True, "types": status.get("types", {}),
                "drafts": sorted(waiting, key=lambda d: d["at"]), "done": status.get("done", [])}

    def decide(self, data: dict[str, Any]) -> dict[str, Any]:
        if set(data) != {"id", "sha256", "say"} or data["say"] not in ("send", "reject"):
            raise Refused("That isn't a request this page makes.")
        view = self.view()
        shown = next((d for d in view["drafts"] if d["id"] == data["id"]), None)
        if shown is None or shown["sha256"] != data["sha256"]:
            raise Refused("That draft has changed or gone. Read it again.")
        if data["say"] == "send" and not view["ready"]:
            raise Refused("Sending is switched off, so nothing was approved.")
        self.decisions.mkdir(mode=0o700, parents=True, exist_ok=True)
        keep(self.decisions / f"{shown['id']}.json", json.dumps({"id": shown["id"], "sha256": shown["sha256"], "say": data["say"]}))
        return self.view()
