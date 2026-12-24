"""The weekly digest as a page, and Chris's ratings of its stories (decision B241).

The finished digests come from a file that a job on the Mac writes and this service can only read. A
rating is one of three answers to one story in one of them, with a reason from a fixed list. That is
the only thing this can save, so there are no words of anyone's in it but ours.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform.pages.roadmap import Refused, keep

ANSWERS = ("more", "fine", "less")
REASONS = ("too basic", "not relevant", "already knew it", "badly written")  # only with "less"
MOST_BYTES = 1_000_000  # of digests, which are held in memory
MOST_EDITIONS = 260  # five years of ratings


class Digests:
    def __init__(self, file: Path, ratings: Path, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.file, self.path, self.clock, self.lock = file, ratings, clock, threading.Lock()
        self.ratings: dict[str, dict[str, Any]] | None = self._ratings()

    def _ratings(self) -> dict[str, dict[str, Any]] | None:
        """None if the file is damaged. It is then left alone, and the digest can still be read."""
        try:
            held = json.loads(self.path.read_text())
            kept = held["ratings"]
            if held["version"] != 1 or not all(isinstance(e, dict) and all(isinstance(r, dict) for r in e.values()) for e in kept.values()):
                return None
            return kept
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def editions(self) -> list[dict[str, Any]]:
        """Newest first. None at all if the file isn't there yet or can't be used."""
        try:
            if self.file.stat().st_size > MOST_BYTES:
                return []
            held = json.loads(self.file.read_text())["editions"]
            return held if isinstance(held, list) and all(isinstance(e["id"], str) and isinstance(e["stories"], list) for e in held) else []
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def view(self) -> dict[str, Any]:
        held = self.editions()
        with self.lock:
            given = self.ratings or {}
            return {"editions": held, "reasons": REASONS, "broken": self.ratings is None,
                    "ratings": {e["id"]: {k: {"said": r.get("said"), "why": r.get("why")} for k, r in given.get(e["id"], {}).items()}
                                for e in held}}

    def rate(self, asked: Any) -> dict[str, Any]:
        """Keep one answer in place of the last one. `said` is null to take it back."""
        if not isinstance(asked, dict) or set(asked) != {"edition", "story", "said", "why"}:
            raise Refused("That isn't a rating this page makes")
        said, why = asked["said"], asked["why"]
        if said not in (*ANSWERS, None) or why not in (*REASONS, None) or (why and said != "less"):
            raise Refused("That isn't one of the answers")
        edition = next((e for e in self.editions() if e["id"] == asked["edition"]), None)
        story = next((s for s in (edition or {}).get("stories", []) if s.get("id") == asked["story"]), None)
        if edition is None or story is None:
            raise Refused("That story isn't in this digest")
        with self.lock:
            if self.ratings is None:
                raise Refused("The ratings file is damaged, so nothing was saved. Ask Claude to look at it")
            ratings = {k: dict(v) for k, v in self.ratings.items()}
            mine = ratings.setdefault(edition["id"], {})
            if said is None:
                mine.pop(story["id"], None)
            else:
                # The source and subject are kept too, because the digest itself is dropped from the file in time.
                mine[story["id"]] = {"said": said, "why": why, "at": self.clock().isoformat(timespec="seconds"), "part": story["part"],
                                     "source": story.get("source"), "subject": story.get("subject")}
            newest = sorted((k for k in ratings if ratings[k]), key=lambda k: int(k))[-MOST_EDITIONS:]
            ratings = {k: ratings[k] for k in newest}
            keep(self.path, json.dumps({"version": 1, "ratings": ratings}, ensure_ascii=False, separators=(",", ":")))
            self.ratings = ratings
        return {"said": said, "why": why}
