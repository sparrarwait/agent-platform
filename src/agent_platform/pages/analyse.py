"""What the roadmap's Analyse button asks the Mac's model, and what code accepts back (B233, B268).

The model is asked up to three narrow questions, one at a time: does it involve money or accounts, which
item is closest, and how do the two compare. Code puts the verdict together. Nothing here changes the roadmap.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VERDICTS = ("add", "have", "replace", "not_now")
NAMES_AN_ITEM = ("have", "replace")
THINKING_TOKENS = 2048


@dataclass(frozen=True)
class Analysis:
    verdict: str
    item: str
    why: str


Chat = Callable[[dict[str, Any]], dict[str, Any]]
QUESTIONS = ("money", "closest", "relation")
NO_ITEM = ("", "empty", "none")  # the model writes the word as often as it leaves the id empty


class Unusable(Exception):
    """The model gave nothing code can use."""


def _state(item: dict[str, Any]) -> str:
    return "built" if item.get("built") else "parked" if item.get("parked") else "not built"


def _line(item: dict[str, Any]) -> str:
    return f"- {item['id']} ({_state(item)}): {item['name']}. {item.get('what', '')}"


def body(system: str, user: str, think: bool = True) -> dict[str, Any]:
    return {"model": "local", "max_tokens": 200 + (THINKING_TOKENS if think else 0), "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": think},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}


def _ask(chat: Chat, system: str, user: str, key: str, good: Callable[[Any], bool], said: list[str]) -> Any:
    """One question. An answer that can't be used is asked for once more without the reasoning (B264)."""
    for think in (True, False):
        answer = chat(body(system, user, think))
        try:
            text = str(answer["choices"][0]["message"]["content"] or "").rsplit("</think>", 1)[-1]
            found = re.search(r"\{.*\}", text, re.DOTALL)
            value = json.loads(found[0])[key]
        except (ValueError, KeyError, TypeError, IndexError):
            continue
        said.append(f"{key}={value}")
        if good(value):
            return value
    raise Unusable(f"no usable answer to the {key} question")


def analyse(chat: Chat, prompts: Mapping[str, str], idea: str, items: Sequence[dict[str, Any]],
            said: list[str]) -> Analysis:
    """The model's three answers, made into a verdict. `said` collects them, for the record."""
    if _ask(chat, prompts["money"], f"The idea:\n{idea}", "yes", lambda v: isinstance(v, bool), said):
        return Analysis("not_now", "", "It involves money, accounts or acting in your name.")
    known = {i["id"]: i for i in items}
    listed = "\n".join(map(_line, items))
    closest = _ask(chat, prompts["closest"], f"The roadmap:\n{listed}\n\nThe idea:\n{idea}", "item",
                   lambda v: isinstance(v, str) and (v in known or v.lower() in NO_ITEM), said)
    if closest not in known:
        return Analysis("add", "", "Nothing on the roadmap is about this.")
    item = known[closest]
    relation = _ask(chat, prompts["relation"], f"The item:\n{_line(item)}\n\nThe idea:\n{idea}", "relation",
                    lambda v: v in ("same", "better", "different"), said)
    if relation == "different":
        return Analysis("add", "", "Nothing on the roadmap is about this.")
    if relation == "better" and not item.get("built"):
        return Analysis("replace", closest, f"A better way than {item['name']}.")
    return Analysis("have", closest, f"Covered by {item['name']}.")


def settle(got: Analysis, items: Sequence[dict[str, Any]]) -> Analysis:
    """What code knows better than the model: an idea the roadmap holds only as parked is not for now."""
    if got.verdict in NAMES_AN_ITEM and next(i for i in items if i["id"] == got.item).get("parked"):
        return Analysis("not_now", "", got.why)
    return got


def load_prompts(directory: Path) -> dict[str, str]:
    return {name: (directory / f"analyse-{name}.md").read_text() for name in QUESTIONS}
