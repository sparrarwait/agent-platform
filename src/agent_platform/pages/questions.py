"""Your marks on the learning area's "what if" questions, kept on the Mac so every device agrees (B180).

A mark is right or wrong against one question the learning area really asks. That is all this can save,
so there are no words of anyone's in it but ours. A mark is held by its page and the question's own
words, so a question that is rewritten starts again.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform.pages.roadmap import Refused, keep

SAID = ("right", "wrong")


class QuestionMarks:
    def __init__(self, file: Path, questions: Iterable[str], clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.path, self.questions, self.clock, self.lock = file, frozenset(questions), clock, threading.Lock()
        self.marks: dict[str, dict[str, str]] | None = self._read()

    def _read(self) -> dict[str, dict[str, str]] | None:
        """None if the file is damaged. It is then left alone, and the pages can still be read."""
        try:
            held = json.loads(self.path.read_text())
            kept = held["marks"]
            return kept if held["version"] == 1 and all(m["said"] in SAID for m in kept.values()) else None
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def view(self) -> dict[str, Any]:
        with self.lock:
            return {"broken": self.marks is None,
                    "marks": {q: m["said"] for q, m in (self.marks or {}).items() if q in self.questions}}

    def mark(self, asked: Any) -> dict[str, Any]:
        """Keep one mark, take one back (`said` is null), or clear them all (`question` is null too)."""
        if not isinstance(asked, dict) or set(asked) != {"question", "said"}:
            raise Refused("That isn't a mark this page makes")
        question, said = asked["question"], asked["said"]
        if said not in (*SAID, None) or (question is None and said is not None):
            raise Refused("That isn't one of the answers")
        if question is not None and (not isinstance(question, str) or question not in self.questions):
            raise Refused("That question isn't in the learning area any more. Reload the page")
        with self.lock:
            if self.marks is None:
                raise Refused("The file of marks is damaged, so nothing was saved. Ask Claude to look at it")
            marks = {} if question is None else {q: m for q, m in self.marks.items() if q != question}
            if said is not None:
                marks[question] = {"said": said, "at": self.clock().isoformat(timespec="seconds")}
            keep(self.path, json.dumps({"version": 1, "marks": marks}, ensure_ascii=False, separators=(",", ":")))
            self.marks = marks
        return self.view()
