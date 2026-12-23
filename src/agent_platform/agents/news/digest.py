"""Claude's choices, checked, and the digest written from them (decision B169).

Claude answers with IDs and short comments. Code looks up every title, link, date and reading
time, keeps the reading inside its limit, and drops a comment holding a number that isn't in what
Claude was shown. The share prices are never shown to a model at all.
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
KEYS = {"week", *MOST}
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


@dataclass
class Choice:
    """What is left of Claude's answer after the checks."""

    week: str = ""
    read: list[tuple[Item, str]] = field(default_factory=list)
    listen: list[tuple[Item, str]] = field(default_factory=list)
    aware: list[tuple[Item, str]] = field(default_factory=list)
    world: list[tuple[list[Event], str]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


def _entries(data: dict[str, Any], name: str, keys: set[str]) -> list[dict[str, Any]]:
    entries = data[name]
    if not isinstance(entries, list) or not all(isinstance(e, dict) and set(e) == keys for e in entries):
        raise ModelRefused(f"`{name}` is not in the agreed form")
    return entries


def _comment(value: Any) -> str:
    text = re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""
    if not text or len(text) > MAX_COMMENT or re.search(r"https?://|www\.", text, re.IGNORECASE):
        raise ModelRefused("a comment is empty, too long or holds a link")
    return text


def choose(answer: str, items: dict[str, Item], shown: dict[str, str], events: dict[str, Event],
           most_minutes: int) -> Choice:
    """`shown` is the text Claude was given for each ID. A malformed answer is refused, never repaired."""
    answer = re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip())
    try:
        data = json.loads(answer)
    except ValueError as exc:
        raise ModelRefused("the answer is not JSON") from exc
    if not isinstance(data, dict) or set(data) != KEYS:
        raise ModelRefused("the answer has the wrong keys")
    choice, used, minutes = Choice(), set(), 0
    for name in ("read", "listen", "aware"):
        kept = getattr(choice, name)
        for entry in _entries(data, name, {"id", "what" if name == "aware" else "why"}):
            key, words = str(entry["id"]), _comment(entry["what" if name == "aware" else "why"])
            item = items.get(key)
            wrong = item is not None and name != "aware" and (item.kind == "podcast") != (name == "listen")
            if item is None or key in used or wrong or len(kept) == MOST[name]:
                choice.dropped.append(f"{name} {key[:10]}: unknown, repeated, the wrong kind or one too many")
                continue
            if name == "read" and minutes + item.minutes > most_minutes:
                choice.dropped.append(f"read {key}: over the reading time")
                continue
            if not _digits(words) <= numbers(shown[key]):
                choice.dropped.append(f"{name} {key}: a number that was not in the article")
                if name == "aware":
                    continue
                words = ""  # still worth reading; its own description is used instead
            minutes += item.minutes if name == "read" else 0
            used.add(key)
            kept.append((item, words))
    for entry in _entries(data, "world", {"ids", "what"}):
        ids, words = entry["ids"], _comment(entry["what"])
        if not isinstance(ids, list) or not ids:
            raise ModelRefused("`world` is not in the agreed form")
        keys = [k for k in dict.fromkeys(map(str, ids)) if k in events and k not in used]
        if not keys or len(choice.world) == MOST["world"]:
            choice.dropped.append(f"world {str(ids)[:40]}: unknown, repeated or one too many")
        elif not _digits(words) <= numbers(" ".join(shown[k] for k in keys)):
            choice.dropped.append(f"world {keys[0]}: a number that was not in the events")
        else:
            used.update(keys)
            choice.world.append(([events[k] for k in keys], words))
    week = _comment(data["week"])
    if _digits(week) <= numbers(" ".join(shown.values())):
        choice.week = week
    else:
        choice.dropped.append("week: a number from nowhere")
    if not choice.read and not choice.world:
        raise ModelRefused("nothing in the answer could be used")
    return choice


def without_claude(items: dict[str, Item], most_minutes: int) -> Choice:
    """The week's articles, newest first, when Claude can't be used. Better than nothing."""
    choice, minutes = Choice(), 0
    for item in sorted(items.values(), key=lambda i: i.published, reverse=True):
        if item.kind == "article" and minutes + item.minutes <= most_minutes and len(choice.read) < MOST["read"]:
            minutes += item.minutes
            choice.read.append((item, ""))
    return choice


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
    lines = [f"- {item.title}", f"  {about}. About {item.minutes} minutes to {verb}.", f"  {words or item.blurb}", f"  {item.url}"]
    return "\n".join(line for line in lines if line.strip())


def write(now: datetime, choice: Choice, prices: list[str], notes: list[str]) -> str:
    """Plain text, because Grafana shows it as it is."""
    minutes = sum(item.minutes for item, _ in choice.read)
    parts = [f"YOUR WEEK, {_day(now.date()).upper()} {now.year}"]
    if choice.week:
        parts.append(choice.week)
    parts.append("SHARE PRICES\n" + "\n".join(prices))
    if choice.read:
        parts.append(f"WHAT TO READ, ABOUT {minutes} MINUTES\n\n" + "\n\n".join(_article(i, w, "read") for i, w in choice.read))
    else:
        parts.append("WHAT TO READ\nNothing new this week.")
    if choice.listen:
        parts.append("TO LISTEN TO, IF YOU HAVE TIME\n\n" + "\n\n".join(_article(i, w, "hear") for i, w in choice.listen))
    if choice.aware:
        parts.append("WORTH KNOWING\n\n" + "\n\n".join(f"- {w}\n  {i.source}: {i.url}" for i, w in choice.aware))
    if choice.world:
        stories = []
        for events, words in choice.world:
            links = list(dict.fromkeys(link for event in events for link in event.links))[:3]
            stories.append(f"- {words}\n" + "\n".join(f"  {outlet}: {url}" for url, outlet in links))
        parts.append("IN THE WORLD\n\n" + "\n\n".join(stories))
    if notes:
        parts.append("ABOUT THIS DIGEST\n" + "\n".join(notes))
    return "\n\n".join(parts)
