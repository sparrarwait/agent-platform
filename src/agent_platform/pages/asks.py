"""What the roadmap page asks the Mac's model, and the answers it shows (decision B269).

The page can't reach a model. It leaves each question as a file in its own folder, and a job on the
Mac (agent_platform.host.analyst) takes it to the `analyst` agent. That job writes the answers to a
file this service can only read.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MOST_WAITING = 5
MOST_BYTES = 1_000_000  # of answers, which are held in memory


def listed(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The roadmap as the model reads it. A gate is a rule about order, not a thing to build."""
    return [{"id": i["id"], "name": i["name"], "what": i.get("what", ""),
             "built": bool(i.get("built") or i.get("done")), "parked": bool(i.get("parked"))}
            for i in items if i.get("kind") != "gate"]


class Asks:
    def __init__(self, waiting: Path, answers: Path) -> None:
        self.folder, self.answers = waiting, answers

    def waiting(self) -> dict[str, str]:
        """Each idea that has no answer yet, and when it was asked about."""
        found = {}
        for path in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
            try:
                ask = json.loads(path.read_text())
                if ask.get("kind") == "chat":  # the chat counts its own (B436)
                    continue
                found[ask["id"]] = ask["at"]
            except (OSError, ValueError, KeyError, TypeError):  # taken away just now
                continue
        return found

    def view(self) -> dict[str, Any]:
        waiting = self.waiting()  # first: a question goes only once its answer is in the file
        try:
            if self.answers.stat().st_size > MOST_BYTES:
                raise ValueError("too big")
            data = json.loads(self.answers.read_text())
            ready, answers = data["ready"] is True, dict(data["answers"])
        except (OSError, ValueError, KeyError, TypeError):  # nothing has been installed to answer
            ready, answers = False, {}
        return {"ready": ready, "waiting": waiting, "answers": answers}
