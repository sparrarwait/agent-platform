"""Studying an idea against everything the platform has, one small question at a time (decision B270).

`analyse.py` sees only the roadmap, so it can't know about an agent or a part that was never on it.
Here the model is shown the rules, the roadmap and what is running, and is asked in turn:

    rule     does the idea break one of our rules?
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
SHELVES = {"roadmap": "On the roadmap", "running": "Running now"}
MOST_FOUND = 3  # from one shelf
MOST_MISSING = 200  # characters

Entry = Mapping[str, Any]
OBJECT = re.compile(r"\{[^{}]*\}")


class Unusable(Exception):
    """The model gave nothing code can use."""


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
    for think in (True, False):
        answer = chat(body(system, user, think))
        try:
            return read(last_object(answer))
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            continue
    raise Unusable


def _line(entry: Entry) -> str:
    return f"- {entry['id']} ({entry['state']}): {entry['name']}. {entry['what']}".rstrip()


def _one_of(value: Any, allowed: Sequence[str]) -> str:
    if value in allowed:
        return value
    raise ValueError(f"not one of {allowed}")


def _id_or_none(value: Any, known: Sequence[str]) -> str:
    return "" if isinstance(value, str) and value.lower() in NO_ITEM else _one_of(value, known)


def _few(value: Any, known: Sequence[str]) -> list[str]:
    """The ids that are real. A list of nothing but made-up ones is no answer."""
    named = [v for v in value if isinstance(v, str) and v.lower() not in NO_ITEM]
    found = [v for v in dict.fromkeys(named) if v in known]
    if named and not found:
        raise ValueError("no real entry named")
    return found[:MOST_FOUND]


def _claim(study: Study, held: Mapping[str, Entry], rules: Mapping[str, str]) -> str:
    if study.verdict == "against":
        return f"The idea must not be done, because it breaks this rule: {rules[study.rule]}"
    facts = "\n".join(_line(held[i]) for i, r in study.related.items() if r != "different") or "- nothing close was found"
    said = {"have": "Nothing needs building, because we already have it"
            + (f" in {held[study.on]['name']}." if study.on else " in these entries together."),
            "add": "It should be built as a new thing, because no entry does this kind of job.",
            "widen": f"{held[study.on]['name']} should be widened to do it. Missing today: {study.missing}" if study.on else ""}
    return f"{said[study.verdict]}\n\nThe entries closest to it:\n{facts}"


def study(chat: Chat, prompts: Mapping[str, str], idea: str, entries: Sequence[Entry], rules: Mapping[str, str]) -> Study:
    got, held = Study(), {e["id"]: e for e in entries}
    about = f"The idea:\n{idea}"
    try:
        _study(chat, prompts, about, held, rules, got)
        sound = ask(chat, prompts["check"], f"{about}\n\nThe judgement:\n{_claim(got, held, rules)}",
                    lambda a: _one_of(a["sound"], (True, False)))
    except Unusable:
        got.steps.append("no usable answer")
        got.verdict = "unsure"
        return got
    got.steps.append(f"check {got.verdict}: {'sound' if sound else 'not sound'}")
    if not sound:
        got.verdict = "unsure"
    return got


def _study(chat: Chat, prompts: Mapping[str, str], about: str, held: Mapping[str, Entry], rules: Mapping[str, str],
           got: Study) -> None:
    listed = "\n".join(f"- {name}: {says}" for name, says in rules.items())
    got.rule = ask(chat, prompts["rule"], f"The rules:\n{listed}\n\n{about}", lambda a: _id_or_none(a["rule"], list(rules)))
    got.steps.append(f"rule {got.rule or 'none'}")
    if got.rule:
        got.verdict = "against"
        return

    found: list[str] = []
    for shelf, title in SHELVES.items():
        there = {i: e for i, e in held.items() if e["shelf"] == shelf}
        if there:
            lines = "\n".join(map(_line, there.values()))
            found += ask(chat, prompts["find"], f"{title}:\n{lines}\n\n{about}", lambda a, k=there: _few(a["entries"], list(k)))
    missing: dict[str, str] = {}
    for name in found:
        relation, lacks = ask(chat, prompts["compare"], f"The entry:\n{_line(held[name])}\n\n{about}",
                              lambda a: (_one_of(a["relation"], ("same", "part", "helps", "different")), str(a.get("missing") or "")))
        got.related[name], missing[name] = relation, " ".join(lacks.split())[:MOST_MISSING]
    got.steps.append("found " + (", ".join(f"{n}={r}" for n, r in got.related.items()) or "nothing"))

    same = [n for n, r in got.related.items() if r == "same" and held[n]["state"] != "parked"]
    close = [n for n, r in got.related.items() if r in ("same", "part")]
    if same:
        got.verdict, got.on = "have", same[0]
    elif not close:
        got.verdict = "add"
    else:
        lines = "\n".join(f"{_line(held[n])} It does not do: {missing[n] or 'not said'}" for n in close)
        best = ask(chat, prompts["choose"], f"The entries:\n{lines}\n\n{about}", lambda a: _one_of(a["best"], (*close, "together", "new")))
        got.steps.append(f"choose {best}")
        if best in held:
            got.verdict, got.on, got.missing = "widen", best, missing[best]
        else:
            got.verdict = "have" if best == "together" else "add"


def load_prompts(directory: Path) -> dict[str, str]:
    return {name: (directory / f"{name}.md").read_text() for name in QUESTIONS}
