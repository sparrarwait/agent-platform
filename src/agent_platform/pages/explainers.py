"""Explanations the owner writes from memory, and how they are marked (learn/explainers/).

The Mac's model is asked about one point at a time: does the explanation say this, and in which words?
Code then does the rest. "Covered" counts only with words that really are in the explanation, and code adds
up the score and says what to read for each point that is missing. The owner can overrule any mark.

Until the made-up cases (config/evals/explainer-marks.yaml) pass on the Mac, the model's marks are shown
as unproven and tick nothing off: only the owner's own marks do. Being told you know something you don't
is the mistake that matters here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from agent_platform.pages.analyse import Chat, Unusable, body

KIND = QUESTION = "explainer"
PROVEN = False  # set once explainer-marks passes on the Mac (B267)
COVERED, MISSED, UNSURE = MARKS = ("covered", "missed", "unsure")
MOST_WORDS, MOST_QUOTE, MOST_TOKENS = 4000, 300, 250
MOST_POINTS = 10  # each may be asked twice, and config/context.yaml allows the analyst 20 calls a run
TRIES = 2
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


def asked(topic: str, says: str, words: str) -> str:
    """The question as the model reads it, and as the harness asks it."""
    return f"Topic: {topic}\n\nThe explanation:\n{words}\n\nThe point:\n{says}"


def request(system: str, topic: str, says: str, words: str) -> dict[str, Any]:
    return {**body(system, asked(topic, says, words), False), "max_tokens": MOST_TOKENS}


def mark(chat: Chat, system: str, topic: str, words: str, points: list[dict[str, Any]],
         said: Callable[[str], None]) -> list[dict[str, str]]:
    """One question for each point, without reasoning, asked twice at most. No usable answer is "unsure"."""
    marks = []
    for point in points:
        found = {"mark": UNSURE, "quote": ""}
        for _ in range(TRIES):
            try:
                text = str(chat(request(system, topic, point["what"], words))["choices"][0]["message"]["content"] or "")
                said(text)
                found = read(text.rsplit("</think>", 1)[-1], words)
                break
            except (Unusable, KeyError, IndexError, TypeError):
                continue
        marks.append({"id": point["id"], **found})
    return marks


def good(marks: Any, points: set[str]) -> bool:
    """Whether an answer from the agent has one mark for each point, in the right form."""
    return (isinstance(marks, list) and len(marks) == len(points)
            and all(isinstance(m, dict) and set(m) == {"id", "mark", "quote"} and all(isinstance(v, str) for v in m.values())
                    and m["mark"] in MARKS and len(m["quote"]) <= MOST_QUOTE for m in marks)
            and {m["id"] for m in marks} == points)


def view(topics: list[dict[str, Any]], tries: dict[str, dict[str, Any]], claude: dict[str, Any],
         answers: dict[str, Any], proven: bool = PROVEN) -> list[dict[str, Any]]:
    """What the page shows. A topic's points are left out until there is a first try at it."""
    shown = []
    for topic in topics:
        mine = sorted(((key, t) for key, t in tries.items() if t["topic"] == topic["id"]), key=lambda x: x[1]["at"])
        ticked: dict[str, str] = {}
        out = []
        for key, held in mine:
            model = {m["id"]: m for m in answers.get(key, {}).get("marks", [])}
            marks = {}
            for point in topic["points"]:
                told = model.get(point["id"], {"mark": "", "quote": ""})
                yours = held["yours"].get(point["id"])
                marks[point["id"]] = {"mark": yours or told["mark"], "quote": "" if yours else told["quote"], "yours": bool(yours)}
                if marks[point["id"]]["mark"] == COVERED and (yours or proven):
                    ticked[point["id"]] = held["at"]
            out.append({"id": key, "at": held["at"], "words": held["words"], "claude": held["claude"], "marks": marks,
                        "covered": sum(m["mark"] == COVERED for m in marks.values())})
        need = topic["id"] in claude
        whole = bool(mine) and len(ticked) == len(topic["points"])
        shown.append({"id": topic["id"], "name": topic["name"], "ask": topic["ask"], "need_claude": need,
                      "points": topic["points"] if mine else [], "total": len(topic["points"]), "ticked": ticked,
                      "done": whole and (not need or any(t["claude"] for _, t in mine)), "tries": out[::-1]})
    return shown
