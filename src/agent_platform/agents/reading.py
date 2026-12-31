"""What the agents that read the web do alike: `news`, Crazy Dave and the two scouts.

Each agent keeps its own identity, settings, sites, budget and journal entries. What is here takes
those as arguments and holds none of its own, so one agent's can't reach another through it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model import Block, ModelRefused, Models

UK = ZoneInfo("Europe/London")
WEEK = timedelta(days=7)
MAX_COMMENT = 450  # characters in one sentence or two from a model
MOST_TEXT = 4_000  # characters of a post or paper: well inside what one block may hold (B116)

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
WORDS = {w: str(i) for i, w in enumerate(_ONES)} | {w: str(20 + 10 * i) for i, w in enumerate(_TENS)}
WORDS |= {f"{t}-{o}": str(20 + 10 * i + n) for i, t in enumerate(_TENS) for n, o in enumerate(_ONES[1:10], 1)}


# --- settings and timetable -------------------------------------------------------------------------


def settings(path: Path, keys: Sequence[str], name: str, error: type[ValueError]) -> dict[str, Any]:
    """An agent's settings file: version 1, with exactly these keys. A spare or missing one is refused."""
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", *keys} or data["version"] != 1:
        raise error(f"{name} has the wrong keys or version")
    return data


def weekly(now: datetime, weekday: int, hour: int) -> datetime:
    """The last time a weekly run should have happened, in UK time. Monday is 0."""
    local = now.astimezone(UK)
    at = (local - timedelta(days=(local.weekday() - weekday) % 7)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return at if at <= local else at - WEEK


def monthly(now: datetime, day: int, hour: int) -> datetime:
    """The last time a monthly run should have happened, in UK time. `day` is one every month has."""
    local = now.astimezone(UK)
    at = local.replace(day=day, hour=hour, minute=0, second=0, microsecond=0)
    return at if at <= local else (at.replace(day=1) - timedelta(days=1)).replace(day=day)


MOST_BYTES = 28_000  # in one journal event: platformd takes 32,768 with the rest of the request


def pieces(rows: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """In order, each small enough for one journal event."""
    groups: list[list[dict[str, Any]]] = [[]]
    size = 0
    for row in rows:
        length = len(json.dumps(row)) + 2
        if groups[-1] and size + length > MOST_BYTES:
            groups.append([])
            size = 0
        groups[-1].append(row)
        size += length
    return groups


# --- the Mac's own model ----------------------------------------------------------------------------


def ask_local(agent: str, appliance: Appliance, limits: context.Limits, prompts: Path, task: str,
              blocks: Sequence[Block], question: str, now: datetime) -> str:
    """One question in a clean context (B115). It costs nothing, so it has no Claude budget and is
    recorded apart from the calls that count towards one."""
    return Models(agent, appliance, limits, 0, prompts, record_as="local_call").ask("local", task, blocks, question, now)


@dataclass
class Silence:
    """For a run that asks about many things one at a time: when to give up on the model."""

    most: int  # things in a row without an answer
    count: int = 0

    def missed(self, exc: ModelRefused) -> None:
        """Raises for the kill switch, or no model at all. One thing the model can't take is only skipped."""
        cause = exc.__cause__
        if isinstance(cause, ApplianceError):
            self.count += 1
            if cause.status == 403 or self.count == self.most:
                raise cause from exc

    def answered(self) -> None:
        self.count = 0


def stop_if_refused(exc: ModelRefused) -> None:
    """403 from the gateway is the kill switch: stop, rather than carry on without a model."""
    cause = exc.__cause__
    if isinstance(cause, ApplianceError) and cause.status == 403:
        raise cause from exc


# --- what an agent reads ------------------------------------------------------------------------------


def cut(text: str) -> str:
    """The start of a long text, saying how much was left out."""
    if len(text) <= MOST_TEXT:
        return text
    kept = text[:MOST_TEXT].rsplit(None, 1)[0]
    return f"{kept}\n[{len(text) - len(kept)} more characters left out]"


# --- checking what a model wrote --------------------------------------------------------------------


def unfence(answer: str) -> str:
    """The answer without the code fence a model may put around JSON."""
    answer = answer.strip()
    if answer.startswith("```"):
        answer = answer.removeprefix("```").removeprefix("json").lstrip()
    return answer.removesuffix("```").rstrip()


def numbers(text: str) -> set[str]:
    """Every number in a text, whether written as 1,250 or as forty-three."""
    found = re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3})", "", text))
    return set(found) | {WORDS[w] for w in re.findall(r"[a-z]+(?:-[a-z]+)?", text.lower()) if w in WORDS}


def _digits(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3})", "", text)))


def checked(words: str, source: str) -> str:
    """A model's sentence, or nothing if it is too long, holds a link or a number that `source` doesn't."""
    words = re.sub(r"\s+", " ", words).strip().strip('"')
    # The local model likes to start with "They would learn"; what it writes is read by Chris.
    words = re.sub(r"^(?:They|You|The reader|This reader) (?:would|will|can) (l)(?=earn)", lambda m: m[1].upper(), words)
    if len(words) > MAX_COMMENT or re.search(r"https?://|www\.", words, re.IGNORECASE):
        return ""
    return words if _digits(words) <= numbers(source) else ""
