"""What the mail page shows, and the one thing it can do: record your yes or no (decision B347).

It reads drafts it can't change, and writes a decision that names the exact draft by its
fingerprint. It holds no sign-in and has no way out, so it can't send anything itself.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_platform.pages import notice
from agent_platform.pages.roadmap import Refused, keep

MOST_DRAFTS, MOST_BYTES = 50, 100_000
SHOWN = ("id", "type", "to", "subject", "body", "at")


class Mail:
    def __init__(self, outbox: Path, decisions: Path, private: Path | None = None) -> None:
        self.outbox, self.decisions, self.private = outbox, decisions, private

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
        shown = {k: draft[k] for k in SHOWN}
        if "start" in draft:
            shown.update(self._notice(draft.get("start")))
        return shown, notice.fingerprint(raw, self.private)

    def _notice(self, start: Any) -> dict[str, Any]:
        """The notice with your details in it, exactly as the gate will write them. Kept nowhere."""
        try:
            if self.private is None or not (self.private / notice.BLANK).is_file():
                raise ValueError
            you = notice.read_details(self.private)
            subject, body = notice.words(str(start), you["first_name"])
            values = notice.fields(you, str(start), "the day it is sent")
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            return {"problem": "Your details or Oracle's form aren't set up: scripts/mail-account.sh details"}
        return {"subject": subject, "body": body, "attachment": notice.ATTACHMENT, "fields": list(values.items())}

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
        if data["say"] == "send" and "problem" in shown:
            raise Refused(shown["problem"])
        if data["say"] == "send" and not view["ready"]:
            raise Refused("Sending is switched off, so nothing was approved.")
        self.decisions.mkdir(mode=0o700, parents=True, exist_ok=True)
        keep(self.decisions / f"{shown['id']}.json", json.dumps({"id": shown["id"], "sha256": shown["sha256"], "say": data["say"]}))
        return self.view()
