"""What the roadmap's Analyse button asks the Mac's model, and what code accepts back (B233, B268).

The model chooses; code checks the choice can be true. Nothing here changes the roadmap.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

VERDICTS = ("add", "have", "replace", "not_now")
NAMES_AN_ITEM = ("have", "replace")
THINKING_TOKENS = 2048
MOST_WHY = 300


@dataclass(frozen=True)
class Analysis:
    verdict: str
    item: str
    why: str


def question(idea: str, items: Sequence[dict[str, Any]]) -> str:
    listed = "\n".join(f"- {i['id']} ({_state(i)}): {i['name']}. {i.get('what', '')}" for i in items)
    return f"The roadmap:\n{listed}\n\nThe idea:\n{idea}"


def _state(item: dict[str, Any]) -> str:
    return "built" if item.get("built") else "parked" if item.get("parked") else "not built"


def settle(got: Analysis, items: Sequence[dict[str, Any]]) -> Analysis:
    """What code knows better than the model: an idea the roadmap holds only as parked is not for now."""
    if got.verdict in NAMES_AN_ITEM and next(i for i in items if i["id"] == got.item).get("parked"):
        return Analysis("not_now", "", got.why)
    return got


def body(system: str, user: str) -> dict[str, Any]:
    return {"model": "local", "max_tokens": 400 + THINKING_TOKENS, "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": True},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}


def read(said: str, items: Sequence[dict[str, Any]]) -> tuple[Analysis | None, str]:
    """The analysis, or why the answer can't be used."""
    said = said.rsplit("</think>", 1)[-1]
    found = re.search(r"\{.*\}", said, re.DOTALL)
    try:
        raw = json.loads(found[0]) if found else None
        verdict, item, why = raw["verdict"], raw.get("item") or "", raw["why"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, "not the JSON asked for"
    if verdict not in VERDICTS or not isinstance(item, str) or not isinstance(why, str) or not why.strip():
        return None, "not the JSON asked for"
    if verdict not in NAMES_AN_ITEM:
        item = ""
    elif item not in {i["id"] for i in items}:
        return None, "named an item that isn't on the roadmap"
    elif verdict == "replace" and next(i for i in items if i["id"] == item).get("built"):
        return None, "would replace something already built"
    return Analysis(verdict, item, why.strip()[:MOST_WHY]), ""
