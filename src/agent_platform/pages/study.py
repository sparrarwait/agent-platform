"""Studying an idea against everything the platform has, one small question at a time (decision B270).

`analyse.py` sees only the roadmap, so it can't know about an agent or a part that was never on it.
Here the model is shown the rules, the roadmap and what is running, and is asked in turn:

    rule     does the idea ask for something our rules never allow?
    find     which entries have most to do with it? Once for each shelf
    compare  how does each of those compare with the idea, and what is missing? One entry at a time
    choose   widen one of them, build something new, or is it all there already?
    check    is that judgement sound?

Code keeps the ids honest and puts the answer together. If the check fails, or a step gives nothing
usable, the answer is "unsure", which means: ask Claude.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_platform.pages.analyse import NO_ITEM, Chat, body

QUESTIONS = ("rule", "find", "compare", "choose", "check")
VERDICTS = ("have", "widen", "add", "against", "unsure")
RELATIONS = ("same", "part", "helps", "different")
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
    related: dict[str, str] = field(default_factory=dict)  # entry: how it compares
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


def ask_compare(chat: Chat, system: str, idea: str, entry: Entry) -> tuple[str, str]:
    """How one entry compares with the idea, and what it lacks."""
    relation, lacks = ask(chat, system, f"The entry:\n{_line(entry)}\n\n{about(idea)}",
                          lambda a: (_one_of(a["relation"], RELATIONS), str(a.get("missing") or "")))
    return relation, " ".join(lacks.split())[:MOST_MISSING]


def _claim(study: Study, held: Mapping[str, Entry], rules: Mapping[str, str]) -> str:
    if study.verdict == "against":
        return f"The idea must not be done, because if it were done, this would happen, which is never allowed: {rules[study.rule]}"
    facts = "\n".join(_line(held[i]) for i, r in study.related.items() if r != "different") or "- nothing close was found"
    said = {"have": "Nothing needs building, because we already have it"
            + (f" in {held[study.on]['name']}." if study.on else " in these entries together."),
            "add": "It should be built as a new thing, because no entry does this kind of job.",
            "widen": f"{held[study.on]['name']} should be widened to do it. Missing today: {study.missing}" if study.on else ""}
    return f"{said[study.verdict]}\n\nThe entries closest to it:\n{facts}"


def ask_check(chat: Chat, system: str, idea: str, judged: Study, held: Mapping[str, Entry], rules: Mapping[str, str]) -> bool:
    return ask(chat, system, f"{about(idea)}\n\nThe judgement:\n{_claim(judged, held, rules)}",
               lambda a: _one_of(a["sound"], (True, False)))


def study(chat: Chat, prompts: Mapping[str, str], idea: str, entries: Sequence[Entry], rules: Mapping[str, str]) -> Study:
    got, held = Study(), {e["id"]: e for e in entries}

    def sound() -> bool:
        said = ask_check(chat, prompts["check"], idea, got, held, rules)
        got.steps.append(f"check {got.verdict}: {'sound' if said else 'not sound'}")
        return said

    try:
        got.rule = ask_rule(chat, prompts["rule"], idea, rules)
        got.steps.append(f"rule {got.rule or 'none'}")
        if got.rule:
            got.verdict = "against"
            if sound():
                return got
            got.rule = ""  # a false alarm, so the idea is studied like any other
        _study(chat, prompts, idea, held, got)
        if not sound():
            got.verdict = "unsure"
    except Unusable as exc:
        got.steps.append(f"no usable answer: {exc}")
        got.verdict = "unsure"
    return got


def _study(chat: Chat, prompts: Mapping[str, str], idea: str, held: Mapping[str, Entry], got: Study) -> None:
    missing: dict[str, str] = {}
    for name in ask_find(chat, prompts["find"], idea, list(held.values())):
        got.related[name], missing[name] = ask_compare(chat, prompts["compare"], idea, held[name])
    got.steps.append("found " + (", ".join(f"{n}={r}" for n, r in got.related.items()) or "nothing"))

    same = [n for n, r in got.related.items() if r == "same" and held[n]["state"] != "parked"]
    close = [n for n, r in got.related.items() if r in ("same", "part")]
    if same:
        got.verdict, got.on = "have", same[0]
    elif not close:
        got.verdict = "add"
    else:
        lines = "\n".join(f"{_line(held[n])} It does not do: {missing[n] or 'not said'}" for n in close)
        best = ask(chat, prompts["choose"], f"The entries:\n{lines}\n\n{about(idea)}", lambda a: _one_of(a["best"], (*close, "together", "new")))
        got.steps.append(f"choose {best}")
        if best in held:
            got.verdict, got.on, got.missing = "widen", best, missing[best]
        else:
            got.verdict = "have" if best == "together" else "add"


def load_prompts(directory: Path) -> dict[str, str]:
    return {name: (directory / f"{name}.md").read_text() for name in QUESTIONS}
