"""Claude's choices, checked, and the digest written from them (decision B169).

Claude answers with IDs only, and the Mac's own model writes the sentences. Code looks up every
title, link, date and reading time, keeps the reading inside its limit, and drops a sentence
holding a number that isn't in its source. The share prices are never shown to a model at all.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.agents.model import ModelRefused
from agent_platform.agents.news.sources import Event, Item

MOST = {"read": 12, "listen": 2, "aware": 5, "world": 8}
LANGCHAIN = "LangChain"  # an `Item.source`
MAX_COMMENT = 450
STALE = timedelta(days=5)  # a long weekend, and a day for the prices to arrive

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
WORDS = {w: str(i) for i, w in enumerate(_ONES)} | {w: str(20 + 10 * i) for i, w in enumerate(_TENS)}
WORDS |= {f"{t}-{o}": str(20 + 10 * i + n) for i, t in enumerate(_TENS) for n, o in enumerate(_ONES[1:10], 1)}


def numbers(text: str) -> set[str]:
    """Every number in a text, whether written as 1,250 or as forty-three."""
    found = re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3})", "", text))
    return set(found) | {WORDS[w] for w in re.findall(r"[a-z]+(?:-[a-z]+)?", text.lower()) if w in WORDS}


def _digits(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3})", "", text)))


def checked(words: str, source: str) -> str:
    """A model's sentence, or nothing if it is too long, holds a link or a number that `source` doesn't."""
    words = re.sub(r"\s+", " ", words).strip().strip('"')
    # The local model likes to start with "They would learn"; the digest speaks to Chris.
    words = re.sub(r"^(?:They|You|The reader|This reader) (?:would|will|can) (l)(?=earn)", lambda m: m[1].upper(), words)
    if len(words) > MAX_COMMENT or re.search(r"https?://|www\.", words, re.IGNORECASE):
        return ""
    return words if _digits(words) <= numbers(source) else ""


@dataclass
class Picks:
    """The IDs left of Claude's answer after the checks. A world story may join several events."""

    read: list[str] = field(default_factory=list)
    listen: list[str] = field(default_factory=list)
    aware: list[str] = field(default_factory=list)
    world: list[list[str]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


@dataclass
class Page:
    """What the digest says: each choice with its sentence."""

    week: str = ""
    read: list[tuple[Item, str]] = field(default_factory=list)
    listen: list[tuple[Item, str]] = field(default_factory=list)
    aware: list[tuple[Item, str]] = field(default_factory=list)
    world: list[tuple[list[Event], str]] = field(default_factory=list)


def choose(answer: str, items: dict[str, Item], events: dict[str, Event], most_minutes: int,
           langchain: dict[str, int]) -> Picks:
    """A malformed answer is refused, never repaired."""
    answer = re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip())
    try:
        data = json.loads(answer)
    except ValueError as exc:
        raise ModelRefused("the answer is not JSON") from exc
    if not isinstance(data, dict) or set(data) != set(MOST) or not all(isinstance(v, list) for v in data.values()):
        raise ModelRefused("the answer has the wrong keys")
    if not all(isinstance(ids, list) and ids for ids in data["world"]) or not all(
            isinstance(key, str) for ids in (data["read"], data["listen"], data["aware"], *data["world"]) for key in ids):
        raise ModelRefused("the answer is not in the agreed form")
    picks, used, minutes = Picks(), set(), 0
    for name in ("read", "listen", "aware"):
        kept = getattr(picks, name)
        for key in data[name]:
            item = items.get(key)
            wrong = item is not None and name != "aware" and (item.kind == "podcast") != (name == "listen")
            if item is None or key in used or wrong or len(kept) == MOST[name]:
                picks.dropped.append(f"{name} {key[:10]}: unknown, repeated, the wrong kind or one too many")
            elif _full(langchain, name, item, [items[k] for k in kept]):
                picks.dropped.append(f"{name} {key}: too much from LangChain")
            elif name == "read" and minutes + item.minutes > most_minutes:
                picks.dropped.append(f"read {key}: over the reading time")
            else:
                minutes += item.minutes if name == "read" else 0
                used.add(key)
                kept.append(key)
    for ids in data["world"]:
        keys = [k for k in dict.fromkeys(ids) if k in events and k not in used]
        if not keys or len(picks.world) == MOST["world"]:
            picks.dropped.append(f"world {str(ids)[:40]}: unknown, repeated or one too many")
        else:
            used.update(keys)
            picks.world.append(keys)
    if not picks.read and not picks.world:
        raise ModelRefused("nothing in the answer could be used")
    return picks


def _full(langchain: dict[str, int], name: str, item: Item, kept: list[Item]) -> bool:
    """Whether LangChain already has its share of this part of the digest."""
    return item.source == LANGCHAIN and name in langchain and sum(i.source == LANGCHAIN for i in kept) >= langchain[name]


def without_claude(items: dict[str, Item], most_minutes: int, langchain: dict[str, int]) -> Picks:
    """The week's articles, newest first, when Claude can't be used. Better than nothing."""
    picks, minutes = Picks(), 0
    for key, item in sorted(items.items(), key=lambda pair: pair[1].published, reverse=True):
        if _full(langchain, "read", item, [items[k] for k in picks.read]):
            continue
        if item.kind == "article" and minutes + item.minutes <= most_minutes and len(picks.read) < MOST["read"]:
            minutes += item.minutes
            picks.read.append(key)
    return picks


# --- the share prices ----------------------------------------------------------------------------


def _day(when: date) -> str:
    return f"{when:%A} {when.day} {when:%B}"


def _change(now: float, before: float) -> str:
    return f"{(now / before - 1) * 100:+.1f}%"


def shares(path: Path, names: dict[str, str], now: datetime) -> list[str]:
    """One line for each share, from the file the Mac's price job leaves (B168)."""
    try:
        held = json.loads(path.read_text())["shares"]
    except (OSError, ValueError, KeyError, TypeError):
        held = {}
    lines = []
    for symbol, name in names.items():
        try:
            at = {k: (date.fromisoformat(held[symbol][k]["day"]), float(held[symbol][k]["close"]))
                  for k in ("latest", "week_before", "last_year")}
            if not all(math.isfinite(close) and close > 0 for _, close in at.values()):
                raise ValueError(symbol)
        except (ValueError, KeyError, TypeError):
            lines.append(f"{name} ({symbol}): no price this week.")
            continue
        day, close = at["latest"]
        old = "  These prices are old: newer ones haven't arrived." if now.date() - day > STALE else ""
        lines.append(f"{name} ({symbol}): ${close:,.2f} at the close on {_day(day)}. "
                     f"Week {_change(close, at['week_before'][1])}. "
                     f"This year {_change(close, at['last_year'][1])}.{old}")
    return lines


# --- the page --------------------------------------------------------------------------------------


def _article(item: Item, words: str, verb: str) -> str:
    about = f"{item.source}, {item.published.day} {item.published:%B}" if item.kind != "paper" else item.source
    lines = [f"- {item.title}", f"  {about}. About {item.minutes} minutes to {verb}.", f"  {words}", f"  {item.url}"]
    return "\n".join(line for line in lines if line.strip())


def stories(page: Page, subjects: dict[str, str]) -> list[dict[str, Any]]:
    """Each story by itself, with an ID to rate it by. `subjects` goes by address."""
    told: list[dict[str, Any]] = []
    for part, chosen in (("read", page.read), ("listen", page.listen), ("aware", page.aware)):
        told += [{"id": f"{part}-{n}", "part": part, "title": i.title, "url": i.url, "source": i.source, "kind": i.kind,
                  "published": i.published.date().isoformat(), "minutes": i.minutes, "words": words, "subject": subjects[i.url]}
                 for n, (i, words) in enumerate(chosen, 1)]
    return told + [{"id": f"world-{n}", "part": "world", "words": words, "links": _links(events)}
                   for n, (events, words) in enumerate(page.world, 1)]


def _links(events: list[Event]) -> list[tuple[str, str]]:
    return list(dict.fromkeys(link for event in events for link in event.links))[:3]


def write(now: datetime, page: Page, prices: list[str], notes: list[str]) -> str:
    """Plain text, because Grafana shows it as it is."""
    minutes = sum(item.minutes for item, _ in page.read)
    parts = [f"YOUR WEEK, {_day(now.date()).upper()} {now.year}"]
    if page.week:
        parts.append(page.week)
    parts.append("SHARE PRICES\n" + "\n".join(prices))
    if page.read:
        parts.append(f"WHAT TO READ, ABOUT {minutes} MINUTES\n\n" + "\n\n".join(_article(i, w, "read") for i, w in page.read))
    else:
        parts.append("WHAT TO READ\nNothing new this week.")
    if page.listen:
        parts.append("TO LISTEN TO, IF YOU HAVE TIME\n\n" + "\n\n".join(_article(i, w, "hear") for i, w in page.listen))
    if page.aware:
        parts.append("WORTH KNOWING\n\n" + "\n\n".join(f"- {w}\n  {i.source}: {i.url}" for i, w in page.aware))
    if page.world:
        told = []
        for events, words in page.world:
            told.append(f"- {words}\n" + "\n".join(f"  {outlet}: {url}" for url, outlet in _links(events)))
        parts.append("IN THE WORLD\n\n" + "\n\n".join(told))
    if notes:
        parts.append("ABOUT THIS DIGEST\n" + "\n".join(notes))
    return "\n\n".join(parts)
