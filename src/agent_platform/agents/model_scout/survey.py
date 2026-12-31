"""Every model that could matter here, read about once and put on one of three lists (decision B427).

Code has already sorted the field by size and software (field.py). The Mac's own model now reads the page of each
model that isn't simply too big, alone, and says what it is for and whether its maker shows any scores. Code then
decides the list, so a page can't talk its model onto one:

- test now: it runs on this Mac as it is.
- compress first: worth having, and too big until somebody shrinks it.
- discount: it never fits, it is made for another job, or its licence isn't one we accept. The reason is kept.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_platform.agents.model import Block
from agent_platform.agents.model_scout import field, research
from agent_platform.agents.reading import unfence

TEST, COMPRESS, DISCOUNT = LISTS = ("test", "compress", "discount")
GENERAL, SPECIAL = USES = ("general", "special")
AGAIN = timedelta(days=180)  # before a page is read again


@dataclass(frozen=True)
class Read:
    """What the Mac's model took from one page."""

    use: str
    claim: str
    evidence: str
    catch: str


def take(ask: Callable[[str, list[Block], str, datetime], str], source: research.Source, now: datetime) -> Read:
    """One page, read alone. The test cases come this way too."""
    return read(ask("survey", [Block(f"The page about {source.title}", source.at, source.text)],
                    "What is this model for? Answer with the JSON object only.", now), source)


def read(answer: str, source: research.Source) -> Read:
    try:
        data = json.loads(unfence(answer))
    except ValueError as exc:
        raise research.Rejected("not JSON") from exc
    if not isinstance(data, dict) or data.get("use") not in USES:
        raise research.Rejected("the wrong form")
    note = research.read_note(json.dumps({k: v for k, v in data.items() if k != "use"}), source)
    return Read(data["use"], note.claim, note.evidence, note.catch) if note else Read(data["use"], "", research.NOTHING, "")


def place(row: Mapping[str, Any], use: str, licences: Collection[str]) -> tuple[str, str]:
    """The list and the reason, from the map's facts first. An unread page is no reason to discount a model."""
    if row["g"] == field.NEVER:
        return DISCOUNT, row["why"]
    if row["lic"] not in licences:
        return DISCOUNT, "Its licence isn't one of the open ones we accept, so somebody would have to read it first."
    if use == SPECIAL:
        return DISCOUNT, "It is made for one special job, not for the general work the agents do."
    return (COMPRESS if row["g"] == field.RESIZE else TEST), row["why"]


def entry(row: Mapping[str, Any], got: Read | None, at: datetime, licences: Collection[str]) -> dict[str, Any]:
    """One model as the journal keeps it."""
    where, why = place(row, got.use if got else "", licences)
    return {"n": row["n"], "l": where, "why": why, "use": got.use if got else "", "c": got.claim if got else "",
            "e": got.evidence if got else "", "x": got.catch if got else "", "at": at.isoformat()}


def again(held: Mapping[str, Any], row: Mapping[str, Any], licences: Collection[str]) -> dict[str, Any]:
    """A page read before, on the list where this month's facts put its model."""
    where, why = place(row, held["use"], licences)
    return {**held, "l": where, "why": why}
