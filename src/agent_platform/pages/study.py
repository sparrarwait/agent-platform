"""Studying an idea against everything the platform has, one small question at a time (decision B270).

`analyse.py` sees only the roadmap, so it can't know about an agent or a part that was never on it.
Here the model is shown the rules, the roadmap and what is running, and is asked in turn:

    rule     does the idea ask for something our rules never allow?
    find     which entries have most to do with it? Once for each shelf
    closest  of those, which one does the same kind of job, and which would only be useful?
    decide   do we have it already, should that entry be widened, or is it a new thing?
    missing  if it should be widened, what for?

The first version asked how each entry compares with the idea, by itself. A small model says "partly" to
nearly all of them. So now it chooses between things set side by side, which it does better. What it
says also shifts with the order things are listed in, so `closest` and `decide` are asked in one order and
then another, and if the two differ a third settles it.

Code keeps the ids honest and puts the answer together. If all three differ, or a step gives nothing
usable, the answer is "unsure", which means: ask Claude.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_platform.pages.analyse import NO_ITEM, Chat, body

QUESTIONS = ("rule", "find", "closest", "decide", "missing")
VERDICTS = ("have", "widen", "add", "against", "unsure")
FITS = {
    "have": "The entry already gives the owner what the idea asks for.",
    "widen": "The entry does this kind of job, but it would have to be widened to give what the idea asks for.",
    "new": "The entry does another job. The idea is a new thing of its own.",
}
SHELVES = {"roadmap": "On the roadmap", "running": "Running now"}
MOST_FOUND = 3  # from one shelf
MOST_MISSING = 200  # characters

Entry = Mapping[str, Any]
NONE_OF_THEM = re.compile(r"\b(empty|none|no|null|n/a)\b", re.IGNORECASE)
OBJECT = re.compile(r"\{[^{}]*\}")


class Unusable(Exception):
    """The model gave nothing code can use. Its words are the end of what it said."""


@dataclass
class Study:
    verdict: str = "unsure"
    on: str = ""  # the entry to widen, or that already does it
    rule: str = ""
    missing: str = ""
    useful: list[str] = field(default_factory=list)  # other entries it could be built with
    sure: bool = True  # no question needed a third vote
    steps: list[str] = field(default_factory=list)  # what was answered, for the record


def last_object(answer: dict[str, Any]) -> dict[str, Any]:
    """The last JSON object in the reply. Models mark off their reasoning in different ways, and it comes first."""
    for text in reversed(OBJECT.findall(str(answer["choices"][0]["message"]["content"] or ""))):
        try:
            return json.loads(text)
        except ValueError:
            continue
    raise ValueError("no JSON object")


def ask(chat: Chat, system: str, user: str, read: Callable[[dict[str, Any]], Any]) -> Any:
    """One question. An answer that can't be used is asked for once more without the reasoning (B264)."""
    answer: dict[str, Any] = {}
    for think in (True, False):
        answer = chat(body(system, user, think))
        try:
            return read(last_object(answer))
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            continue
    raise Unusable(ending(answer))


def ending(answer: dict[str, Any], most: int = 100) -> str:
    try:
        return " ".join(str(answer["choices"][0]["message"]["content"] or "").split())[-most:]
    except (KeyError, IndexError, TypeError):
        return ""


def _line(entry: Entry) -> str:
    return f"- {entry['id']} ({entry['state']}): {entry['name']}. {entry['what']}".rstrip()


def _one_of(value: Any, allowed: Sequence[str]) -> str:
    if value in allowed:
        return value
    raise ValueError(f"not one of {allowed}")


def id_or_none(value: Any, known: Sequence[str]) -> str:
    """The id named, or nothing. Asked for an empty id, a model may write null, "none" or "no match" instead,
    and it may put an id in brackets or a sentence."""
    text = "" if value is None or value == [] else str(value).strip()
    if text.lower() in NO_ITEM or text in known:
        return "" if text.lower() in NO_ITEM else text
    named = {i for i in known if re.search(rf"(?<![\w-]){re.escape(i)}(?![\w-])", text)}
    if len(named) == 1:
        return named.pop()
    if not named and NONE_OF_THEM.search(text):
        return ""
    raise ValueError("no one id named")


def _few(value: Any, known: Sequence[str]) -> list[str]:
    """The ids that are real. A list of nothing but made-up ones is no answer."""
    named = [v for v in value if isinstance(v, str) and v.lower() not in NO_ITEM]
    found = [v for v in dict.fromkeys(named) if v in known]
    if named and not found:
        raise ValueError("no real entry named")
    return found[:MOST_FOUND]


def about(idea: str) -> str:
    return f"The idea:\n{idea}"


def ask_rule(chat: Chat, system: str, idea: str, rules: Mapping[str, str]) -> str:
    listed = "\n".join(f"- {name}: {says}" for name, says in rules.items())
    return ask(chat, system, f"What must never happen:\n{listed}\n\n{about(idea)}", lambda a: id_or_none(a["rule"], list(rules)))


def ask_find(chat: Chat, system: str, idea: str, entries: Sequence[Entry]) -> list[str]:
    """The closest few from each shelf."""
    found: list[str] = []
    for shelf, title in SHELVES.items():
        there = [e for e in entries if e["shelf"] == shelf]
        if there:
            lines, known = "\n".join(map(_line, there)), [e["id"] for e in there]
            found += ask(chat, system, f"{title}:\n{lines}\n\n{about(idea)}", lambda a, known=known: _few(a["entries"], known))
    return found


def ask_closest(chat: Chat, system: str, idea: str, entries: Sequence[Entry]) -> tuple[str, tuple[str, ...]]:
    """The one entry that does the same kind of job, if any, and those that would be useful."""
    known = [e["id"] for e in entries]

    def read(answer: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
        closest, useful = id_or_none(answer["closest"], known), answer.get("useful")
        return closest, tuple(u for u in known if u != closest and u in (useful if isinstance(useful, list) else []))

    return ask(chat, system, "The entries:\n" + "\n".join(map(_line, entries)) + f"\n\n{about(idea)}", read)


def ask_decide(chat: Chat, system: str, idea: str, entry: Entry, turn: int = 0) -> str:
    """Have it, widen it, or new. `turn` moves the three round."""
    choices = "\n".join(f"- {name}: {says}" for name, says in turned(list(FITS.items()), turn))
    return ask(chat, system, f"The entry:\n{_line(entry)}\n\n{about(idea)}\n\nWhich fits best?\n{choices}", lambda a: _one_of(a["fits"], tuple(FITS)))


def ask_missing(chat: Chat, system: str, idea: str, entry: Entry) -> str:
    def read(answer: dict[str, Any]) -> str:
        said = " ".join(str(answer["missing"] or "").split())[:MOST_MISSING]
        if said.lower().rstrip(".") in ("", *NO_ITEM):
            raise ValueError("nothing named")
        return said

    return ask(chat, system, f"The entry:\n{_line(entry)}\n\n{about(idea)}", read)


def turned(things: Sequence[Any], turn: int) -> list[Any]:
    """The same things in another order. The second is the first backwards, so what was first is last."""
    if turn == 1:
        return list(reversed(things))
    middle = len(things) // 2 if turn else 0
    return [*things[middle:], *things[:middle]]


def vote(asked: Callable[[int], Any], key: Callable[[Any], str] = str) -> tuple[list[Any], bool]:
    """Ask in one order and then another, and in a third if they differ. The answers that agree, and whether two were enough."""
    answers: list[Any] = []
    for turn in range(3):
        try:
            answers.append(asked(turn))
        except Unusable:
            continue
        most, times = Counter(map(key, answers)).most_common(1)[0]
        if times == 2:  # noqa: PLR2004
            return [a for a in answers if key(a) == most], turn == 1
    raise Unusable("no two answers agreed: " + ", ".join(key(a) or "none" for a in answers))


def study(chat: Chat, prompts: Mapping[str, str], idea: str, entries: Sequence[Entry], rules: Mapping[str, str]) -> Study:
    got, held = Study(), {e["id"]: e for e in entries}
    try:
        got.rule = ask_rule(chat, prompts["rule"], idea, rules)
        got.steps.append(f"rule {got.rule or 'none'}")
        if got.rule:
            got.verdict = "against"
        else:
            _study(chat, prompts, idea, held, got)
    except Unusable as exc:
        got.steps.append(f"no usable answer: {exc}")
        got.verdict = "unsure"
    return got


def _study(chat: Chat, prompts: Mapping[str, str], idea: str, held: Mapping[str, Entry], got: Study) -> None:
    found = [held[name] for name in ask_find(chat, prompts["find"], idea, list(held.values()))]
    got.steps.append("found " + (" ".join(e["id"] for e in found) or "nothing"))
    if not found:
        got.verdict = "add"
        return
    said, got.sure = vote(lambda turn: ask_closest(chat, prompts["closest"], idea, turned(found, turn)), key=lambda a: a[0])
    closest = said[0][0]
    got.useful = list(dict.fromkeys(u for _, useful in said for u in useful))
    got.steps.append(f"closest {closest or 'none'}{'' if got.sure else ' (2 of 3)'}, useful {' '.join(got.useful) or 'none'}")
    if not closest:
        got.verdict = "add"
        return
    fits, sure = vote(lambda turn: ask_decide(chat, prompts["decide"], idea, held[closest], turn))
    got.sure = got.sure and sure
    got.steps.append(f"decide {fits[0]}{'' if sure else ' (2 of 3)'}")
    if fits[0] == "new":
        got.verdict = "add"
        got.useful.append(closest)
        return
    got.verdict, got.on = fits[0], closest
    if held[closest]["state"] == "parked":
        got.verdict = "widen"  # it was put aside, so nobody has it
    if got.verdict == "widen":
        got.missing = ask_missing(chat, prompts["missing"], idea, held[closest])
        got.steps.append(f"missing: {got.missing}")


def load_prompts(directory: Path) -> dict[str, str]:
    return {name: (directory / f"{name}.md").read_text() for name in QUESTIONS}
