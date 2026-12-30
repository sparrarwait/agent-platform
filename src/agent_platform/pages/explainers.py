"""Explanations the owner writes from memory, how they are marked, and how the marking improves (B421).

The Mac's model is asked about one point at a time: does the explanation say this, and in which words?
Then Claude marks the whole of it without seeing those marks. "Covered" counts only with words that really
are in the explanation. Code adds up the score and says what to read for each point that is missing. The
owner can overrule any mark, so the final mark is the owner's, or else Claude's, or else the Mac's model's.

Each explanation marked by both is a fresh test of the Mac's model, because it answered first. Where it was
wrong, those words go into its next question on that point. Once it is right often enough it marks by
itself, and Claude then checks one explanation in five. If it slips, Claude checks them all again.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from agent_platform.pages.analyse import Chat, Unusable, body

KIND = QUESTION = "explainer"
COVERED, MISSED, UNSURE = MARKS = ("covered", "missed", "unsure")
MOST_WORDS, MOST_QUOTE, MOST_TOKENS = 4000, 300, 250
MOST_POINTS = 10  # each may be asked twice, and Claude once: config/context.yaml allows the analyst 21 calls a run
TRIES = 2
MOST_WHY, MOST_COMMENT = 300, 500
MOST_LEARNED = 3  # past mistakes shown with one point
# When the Mac's model may mark by itself: over the last LOOK_BACK points that Claude marked too, at least RIGHT
# of them right, and no more than FALSE_TICKS ticked that weren't there.
LOOK_BACK, RIGHT, FALSE_TICKS = 100, 95, 2
SAMPLE = 5  # once it does, Claude still checks one explanation in this many
FEWEST_WORDS = 3  # in a quote: "the key" proves nothing


def _plain(text: str) -> str:
    """Letters and digits only, so that a quote matches whatever its spacing, capitals and punctuation."""
    return " ".join(re.findall(r"[^\W_]+", re.sub(r"['’]", "", text.lower())))


def quoted(quote: str, words: str) -> bool:
    """Whether these really are the owner's words, one after the other."""
    held = _plain(quote)
    return len(held.split()) >= FEWEST_WORDS and f" {held} " in f" {_plain(words)} "


def read(text: str, words: str) -> dict[str, str]:
    """The model's mark. "Covered" without the owner's own words behind it is only "unsure"."""
    try:
        got = json.loads(text[text.index("{"):text.rindex("}") + 1])
        mark, quote = got["mark"], " ".join(got["quote"].split())
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise Unusable(str(exc)) from exc
    if mark not in MARKS:
        raise Unusable("no such mark")
    if mark != COVERED:
        return {"mark": mark, "quote": ""}
    if len(quote) > MOST_QUOTE or not quoted(quote, words):
        return {"mark": UNSURE, "quote": ""}
    return {"mark": mark, "quote": quote}


def asked(topic: str, says: str, words: str, learned: Sequence[dict[str, str]] = ()) -> str:
    """The question as the model reads it, and as the harness asks it."""
    past = "".join(f'\n- "{x["words"]}": {x["mark"]}' for x in learned)
    return (f"Topic: {topic}\n\nThe explanation:\n{words}\n\nThe point:\n{says}"
            + (f"\n\nWords from earlier explanations, and the right mark for this point:{past}" if past else ""))


def request(system: str, topic: str, says: str, words: str, learned: Sequence[dict[str, str]] = ()) -> dict[str, Any]:
    return {**body(system, asked(topic, says, words, learned), False), "max_tokens": MOST_TOKENS}


def mark(chat: Chat, system: str, topic: str, words: str, points: list[dict[str, Any]],
         said: Callable[[str], None], learned: Sequence[dict[str, str]] = ()) -> list[dict[str, str]]:
    """One question for each point, without reasoning, asked twice at most. No usable answer is "unsure"."""
    marks = []
    for point in points:
        found = {"mark": UNSURE, "quote": ""}
        question = request(system, topic, point["what"], words, [x for x in learned if x["point"] == point["id"]])
        for _ in range(TRIES):
            try:
                text = str(chat(question)["choices"][0]["message"]["content"] or "")
                said(text)
                found = read(text.rsplit("</think>", 1)[-1], words)
                break
            except (Unusable, KeyError, IndexError, TypeError):
                continue
        marks.append({"id": point["id"], **found})
    return marks


def read_check(text: str, words: str, points: list[dict[str, Any]]) -> tuple[dict[str, dict[str, str]], str]:
    """Claude's mark for every point, held to the same rule about quotes, and its comment."""
    try:
        got = json.loads(text[text.index("{"):text.rindex("}") + 1])
        marks = {m["id"]: {**read(json.dumps(m), words), "why": " ".join(m["why"].split())[:MOST_WHY]} for m in got["marks"]}
        comment = " ".join(got["comment"].split())[:MOST_COMMENT]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise Unusable(str(exc)) from exc
    if set(marks) != {p["id"] for p in points}:
        raise Unusable("not one mark for each point")
    return marks, comment


def together(local: list[dict[str, str]], claude: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    """Both marks for each point, side by side. Claude's are empty where it didn't check."""
    none = {"mark": "", "quote": "", "why": ""}
    return [{**m, "claude": c["mark"], "claude_quote": c["quote"], "why": c["why"]}
            for m in local for c in [claude.get(m["id"], none)]]


FORM = {"id", "mark", "quote", "claude", "claude_quote", "why"}


def good(marks: Any, points: set[str]) -> bool:
    """Whether an answer from the agent has one pair of marks for each point, in the right form."""
    return (isinstance(marks, list) and len(marks) == len(points)
            and all(isinstance(m, dict) and set(m) == FORM and all(isinstance(v, str) for v in m.values())
                    and m["mark"] in MARKS and m["claude"] in ("", *MARKS) and len(m["why"]) <= MOST_WHY
                    and max(len(m["quote"]), len(m["claude_quote"])) <= MOST_QUOTE for m in marks)
            and {m["id"] for m in marks} == points)


def good_learned(learned: Any) -> bool:
    return isinstance(learned, list) and all(
        isinstance(x, dict) and set(x) == {"point", "words", "mark"} and all(isinstance(v, str) for v in x.values())
        and x["mark"] in MARKS and len(x["words"]) <= MOST_QUOTE for x in learned)


@dataclass(frozen=True)
class Pair:
    """One point that both models marked, and what the right mark turned out to be."""

    topic: str
    point: str
    words: str  # the whole explanation
    local: dict[str, str]
    right: str
    claude_quote: str
    model: str  # which of the Mac's models marked it

    @property
    def ticked(self) -> bool:
        return self.local["mark"] == COVERED

    @property
    def there(self) -> bool:
        return self.right == COVERED


def pairs(tries: dict[str, dict[str, Any]], answers: dict[str, Any]) -> list[Pair]:
    """Oldest first. An explanation Claude hasn't checked tells us nothing about the Mac's model."""
    return [Pair(held["topic"], m["id"], held["words"], m, held["yours"].get(m["id"]) or m["claude"], m["claude_quote"],
                 answers[key].get("model", ""))
            for key, held in sorted(tries.items(), key=lambda x: x[1]["at"])
            for m in answers.get(key, {}).get("marks", []) if m["claude"]]


def lesson(pair: Pair) -> dict[str, str] | None:
    """The words that show the Mac's model where it went wrong, if there are any to show."""
    words = pair.local["quote"] if pair.ticked else pair.claude_quote
    if pair.ticked == pair.there or not words:
        return None
    return {"point": pair.point, "words": words, "mark": COVERED if pair.there else MISSED}


def learned(topic: str, found: list[Pair]) -> list[dict[str, str]]:
    """The latest few mistakes on each point of a topic, to go with the next question about it."""
    kept: dict[str, list[dict[str, str]]] = {}
    for pair in reversed(found):
        taught = lesson(pair) if pair.topic == topic else None
        if taught and len(kept.setdefault(pair.point, [])) < MOST_LEARNED:
            kept[pair.point].append(taught)
    return [x for one in kept.values() for x in one]


def standing(found: list[Pair]) -> dict[str, Any]:
    """How the Mac's model is doing against the right marks, and whether it may mark by itself.

    A point isn't counted when the explanation reuses words that an earlier mistake on it has already taught:
    the model was told that answer. A new model on the Mac starts again from nothing."""
    counted: list[Pair] = []
    taught: dict[tuple[str, str], list[str]] = {}
    for pair in found:
        told = taught.setdefault((pair.topic, pair.point), [])
        if pair.model == found[-1].model and not any(quoted(words, pair.words) for words in told):
            counted.append(pair)
        if new := lesson(pair):
            told.append(new["words"])
    last = counted[-LOOK_BACK:]
    right = sum(p.ticked == p.there for p in last)
    false = sum(p.ticked and not p.there for p in last)
    return {"points": len(last), "right": right, "false_ticks": false, "needs": LOOK_BACK, "bar": RIGHT, "most_false": FALSE_TICKS,
            "alone": len(last) == LOOK_BACK and right >= RIGHT and false <= FALSE_TICKS}


def view(topics: list[dict[str, Any]], tries: dict[str, dict[str, Any]], answers: dict[str, Any],
         alone: bool) -> list[dict[str, Any]]:
    """What the page shows. A topic's points are left out until there is a first try at it."""
    shown = []
    for topic in topics:
        mine = sorted(((key, t) for key, t in tries.items() if t["topic"] == topic["id"]), key=lambda x: x[1]["at"])
        ticked: dict[str, str] = {}
        out = []
        for key, held in mine:
            told = {m["id"]: m for m in answers.get(key, {}).get("marks", [])}
            marks = {p["id"]: _final(told.get(p["id"]), held["yours"].get(p["id"]), alone) for p in topic["points"]}
            ticked |= {p: held["at"] for p, m in marks.items() if m["mark"] == COVERED and m["counts"]}
            out.append({"id": key, "at": held["at"], "words": held["words"], "marks": marks,
                        "checked": any(m["claude"] for m in told.values()),
                        "covered": sum(m["mark"] == COVERED for m in marks.values())})
        shown.append({"id": topic["id"], "name": topic["name"], "ask": topic["ask"],
                      "points": topic["points"] if mine else [], "total": len(topic["points"]), "ticked": ticked,
                      "done": len(ticked) == len(topic["points"]), "tries": out[::-1]})
    return shown


def _final(told: dict[str, str] | None, yours: str | None, alone: bool) -> dict[str, Any]:
    """The mark that stands, whose it is, and whether it can tick the point off."""
    told = told or dict.fromkeys(FORM, "")
    if yours:
        by, held, quote = "you", yours, ""
    elif told["claude"]:
        by, held, quote = "claude", told["claude"], told["claude_quote"]
    else:
        by, held, quote = "local", told["mark"], told["quote"]
    return {"mark": held, "by": by, "quote": quote, "why": told["why"] if by == "claude" else "", "local": told["mark"],
            "counts": by != "local" or alone}
