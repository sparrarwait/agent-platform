"""What could be better here (decision B213): the models' answers, checked.

The Mac's own model reads each new thing alone and says which part of the platform it touches.
Claude then judges the closest few, once a month. Code supplies every link, date and source, holds
the list to its limits, and drops a suggestion that names no decision of ours or a number that
isn't in what it was shown.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_platform.agents.architecture_scout.sources import Item
from agent_platform.agents.news.digest import checked

CHANGES, OTHERS = ("add", "replace"), ("already", "not")
MOST_CHANGES, MOST_OTHERS = 3, 4
RISKS = ("low", "medium", "high")
LONGEST = {"title": 100, "why": 450, "cost": 220}


class Rejected(Exception):
    """An answer we don't use. The message is fixed text, never the model's words."""


@dataclass(frozen=True)
class Part:
    name: str
    ours: str
    what: str
    decisions: tuple[str, ...]


@dataclass(frozen=True)
class Match:
    item: Item
    part: str
    strong: bool
    claim: str


def _object(answer: str) -> dict[str, Any]:
    try:
        data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip()))
    except ValueError as exc:
        raise Rejected("not JSON") from exc
    if not isinstance(data, dict):
        raise Rejected("the wrong form")
    return data


def read_match(answer: str, item: Item, parts: Mapping[str, Part]) -> Match | None:
    """Which part of ours this touches, or None. A malformed answer is never repaired."""
    data = _object(answer)
    if set(data) != {"part", "match", "claim"} or not all(isinstance(v, str) for v in data.values()):
        raise Rejected("the wrong form")
    if data["part"] == "none":
        return None
    if data["part"] not in parts or data["match"] not in ("strong", "weak"):
        raise Rejected("the wrong form")
    claim = checked(data["claim"], f"{item.title} {item.text}")
    if len(claim) < 20:
        raise Rejected("no usable claim, or a link or number that isn't in the text")
    return Match(item, data["part"], data["match"] == "strong", claim)


def read_verdicts(answer: str, shown: Mapping[str, tuple[Match, str]], parts: Mapping[str, Part]) -> tuple[list[dict[str, str]], int]:
    """Claude's suggestions that pass, and how many didn't. `shown` maps an ID to a match and all Claude saw of it."""
    data = _object(answer)
    if set(data) != {"suggestions"} or not isinstance(data["suggestions"], list):
        raise Rejected("the wrong form")
    kept, dropped, used = [], 0, set()
    for given in data["suggestions"]:
        made = _verdict(given, shown, parts)
        group = CHANGES if made and made["verdict"] in CHANGES else OTHERS
        full = sum(k["verdict"] in group for k in kept) >= (MOST_CHANGES if group is CHANGES else MOST_OTHERS)
        if made is None or full or made["url"] in used:
            dropped += 1
            continue
        used.add(made["url"])
        kept.append(made)
    order = [*CHANGES, *OTHERS]
    return sorted(kept, key=lambda k: order.index(k["verdict"])), dropped


def _verdict(given: Any, shown: Mapping[str, tuple[Match, str]], parts: Mapping[str, Part]) -> dict[str, str] | None:
    fields = {"id", "verdict", "decision", "title", "why", "cost", "risk"}
    if not isinstance(given, dict) or set(given) != fields or not all(isinstance(v, str) for v in given.values()):
        return None
    if given["id"] not in shown or given["verdict"] not in (*CHANGES, *OTHERS) or given["risk"] not in RISKS:
        return None
    match, seen = shown[given["id"]]
    part = parts[match.part]
    if given["decision"] not in part.decisions:
        return None
    words = {name: checked(given[name], f"{seen} {part.what} {given['decision']}") for name in LONGEST}
    if not all(words.values()) or any(len(words[n]) > most for n, most in LONGEST.items()):
        return None
    item = match.item
    return {"verdict": given["verdict"], "decision": given["decision"], "risk": given["risk"], **words, "area": match.part,
            "source": item.title, "kind": item.kind, "url": item.url, "date": item.published.isoformat(),
            "strength": strength(item)}


def strength(item: Item) -> str:
    """How far to trust it, worked out by code."""
    if item.kind == "Paper":
        return "One paper, by someone on the map. Not checked against others."
    if item.kind == "Release":
        return "The maker's own release notes."
    return f"One {item.kind.lower()}, not checked against anything else."


def shortlist(matches: Sequence[Match], most: int) -> list[Match]:
    """The strong matches, taking turns between the parts so that one busy subject can't fill the list."""
    waiting: dict[str, list[Match]] = {}
    for m in matches:
        if m.strong:
            waiting.setdefault(m.part, []).append(m)
    chosen: list[Match] = []
    while waiting and len(chosen) < most:
        for part in list(waiting):
            chosen.append(waiting[part].pop(0))
            if not waiting[part]:
                del waiting[part]
    return chosen[:most]
