"""What the strategy sweeps are asked (decisions B138 and B147).

`config/sweep-questions.yaml` names each question, the settings it may change and the result
that would change them. `expand` checks the list and works out every variant; `send` passes it to
the database by the B111 route whenever it has changed. The database refuses anything outside
the ranges too.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
import tempfile
from collections.abc import Sequence
from dataclasses import astuple
from datetime import datetime
from pathlib import Path

from agent_platform.backup.nightly import Bucket
from agent_platform.investment.backtest import RANGES, Settings

PREFIX = "questions/"
MOST = 5000  # variants in one question: a bigger one is trying everything, not asking something


class QuestionError(ValueError):
    """A question that doesn't say what it could change, or asks for something not allowed."""


def expand(questions: Sequence[dict]) -> list[dict]:
    """The questions with every variant spelled out, the current rules always first."""
    out: list[dict] = []
    for q in questions:
        name = q.get("id") if isinstance(q, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9-]{3,60}", name) or name in {o["id"] for o in out}:
            raise QuestionError(f"{name!r}: every question needs its own short id")
        if set(q) != {"id", "question", "vary", "changes_when"}:
            raise QuestionError(f"{name}: needs exactly id, question, vary and changes_when")
        for part in ("question", "changes_when"):
            if not isinstance(q[part], str) or not 20 <= len(q[part]) <= 400:
                raise QuestionError(f"{name}: {part} must be a sentence")
        vary = q["vary"]
        if not isinstance(vary, dict) or not vary or set(vary) - set(RANGES):
            raise QuestionError(f"{name}: vary must name settings a sweep may change: {', '.join(RANGES)}")
        if any(not isinstance(v, list) or len(set(v)) < 2 for v in vary.values()):
            raise QuestionError(f"{name}: each setting needs at least two values to compare")
        try:
            variants = [Settings()] + [Settings(**dict(zip(vary, values, strict=True)))
                                       for values in itertools.product(*vary.values())]
        except ValueError as exc:
            raise QuestionError(f"{name}: {exc}") from None
        variants = list(dict.fromkeys(variants))
        if len(variants) > MOST:
            raise QuestionError(f"{name}: {len(variants)} variants is too many; the most is {MOST}")
        out.append({"id": name, "question": q["question"], "changes": ", ".join(vary),
                    "changes_when": q["changes_when"], "variants": [astuple(v) for v in variants]})
    if not out:
        raise QuestionError("no questions")
    return out


def send(source: Path, sent: Path, bucket: Bucket, now: datetime) -> str | None:
    """Send the list if it has changed. `source` is the YAML file as JSON, as the playbook leaves it."""
    body = json.dumps(expand(json.loads(source.read_text())), separators=(",", ":"))
    digest = hashlib.sha256(body.encode()).hexdigest()
    if sent.exists() and sent.read_text() == digest:
        return None
    with tempfile.TemporaryDirectory(prefix="questions-") as tmp:
        file = Path(tmp) / "questions.json"
        file.write_text(body)
        name = f"{PREFIX}{now:%Y%m%dT%H%M%SZ}.json"
        bucket.put(name, file)
    sent.write_text(digest)
    return name
