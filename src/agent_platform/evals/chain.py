"""A chain of steps over a few pieces of text, with a record of every step (decision B272).

The model or code makes something, a person marks it, and both are kept: what went in, what the model was
shown, what came out, the check, the person's change and the time each took. Nothing here knows what the
text is or what the steps do, so another job can use it with steps of its own.

A step has a `name` and two methods. `make(record)` returns `input`, `shown`, `output` and `check`.
`mark(record)` asks the person and returns their change. It may also have `before(records)`, for anything
the person must write before they see what is made.

Each item has one file, saved after everything that happens, so a run can be stopped at any point. Every
item has a step made before the person is asked to mark any of them, so the waiting comes in one block.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

Record = dict[str, Any]
ID = re.compile(r"[a-z0-9][a-z0-9-]*")


class ChainError(ValueError):
    """The items, or a kept record, can't be used."""


class Step(Protocol):
    name: str

    def make(self, record: Record) -> dict[str, Any]: ...
    def mark(self, record: Record) -> dict[str, Any]: ...


def save(path: Path, record: Record) -> None:
    """All of it or none of it: a stop half way never leaves half a record."""
    spare = path.with_suffix(".new")
    spare.write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n")
    os.replace(spare, path)


def records(job: str, items: Sequence[Mapping[str, Any]], folder: Path) -> list[Record]:
    """One record for each item: the kept one, or a new one. The item's text never changes under it."""
    ids = [str(i.get("id", "")) for i in items]
    if len(set(ids)) != len(ids) or not all(ID.fullmatch(i) for i in ids):
        raise ChainError("every item needs an id of its own, in small letters, figures and hyphens")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    made = []
    for item in items:
        path = folder / f"{item['id']}.json"
        record = json.loads(path.read_text()) if path.exists() else {"job": job, "id": item["id"], "text": item["text"], "steps": {}}
        if record["text"] != item["text"] or record["job"] != job:
            raise ChainError(f"{path} was kept for other words. Move it away to start {item['id']} again")
        # What the person wrote for themselves is added to the record when it arrives, and never replaced.
        record.update({k: v for k, v in item.items() if k not in ("id", "text", "steps", "job") and k not in record})
        save(path, record)
        made.append(record)
    return made


def run(job: str, items: Sequence[Mapping[str, Any]], steps: Sequence[Step], folder: Path,
        say: Callable[[str], None], clock: Callable[[], float] = time.monotonic) -> list[Record]:
    """Every step over every item, going on from whatever is already kept."""
    held = records(job, items, folder)

    def keep(record: Record) -> None:
        save(folder / f"{record['id']}.json", record)

    for step in steps:
        if before := getattr(step, "before", None):
            for record in held:
                before(record)
                keep(record)
        for record in held:
            if step.name not in record["steps"]:
                say(f"  {step.name}: working on {record['id']}")
                start = clock()
                made = step.make(record)
                record["steps"][step.name] = made | {"seconds": round(clock() - start, 1)}
                keep(record)
        for record in held:
            kept = record["steps"][step.name]
            if "change" not in kept:
                start = clock()
                change = step.mark(record)
                kept |= {"change": change, "mark_seconds": round(clock() - start, 1)}
                keep(record)
    return held
