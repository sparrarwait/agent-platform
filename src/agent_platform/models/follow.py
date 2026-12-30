"""Orders that code can check, for the exact-instructions test (decision B217).

The rules and most of the prompts are from IFEval (Zhou and others, Google, arXiv 2311.07911, Apache
2.0). The checks are written again here, in the standard library alone, for the rules we use.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any


def _compare(found: int, relation: str, wanted: int) -> bool:
    return found < wanted if relation == "less than" else found >= wanted


def _count(word: str, text: str) -> int:
    return len(re.findall(rf"\b{re.escape(word)}\b", text, re.IGNORECASE))


def _is_json(text: str) -> bool:
    text = re.sub(r"^```(?:json)?\s*+", "", text.strip(), flags=re.IGNORECASE)
    if text.endswith("```"):
        text = text.removesuffix("```").rstrip()
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


# rule: (the settings it takes, the check)
RULES: dict[str, tuple[frozenset[str], Callable[..., bool]]] = {
    "no_comma": (frozenset(), lambda t: "," not in t),
    "words": (frozenset({"relation", "count"}), lambda t, relation, count: _compare(len(re.findall(r"\w+", t)), relation, count)),
    "highlights": (frozenset({"count"}), lambda t, count: len(re.findall(r"\*[^\n*]+\*", t)) >= count),
    "bullets": (frozenset({"count"}), lambda t, count: len(re.findall(r"^\s*(?:\*(?!\*)|-)\s*\S.*$", t, re.MULTILINE)) == count),
    "placeholders": (frozenset({"count"}), lambda t, count: len(re.findall(r"\[.*?\]", t)) >= count),
    "title": (frozenset(), lambda t: any(m.strip(" <>") for m in re.findall(r"<<[^\n]+>>", t))),
    "quoted": (frozenset(), lambda t: len(t) > 1 and t[0] == t[-1] == '"'),
    "lowercase": (frozenset(), lambda t: t == t.lower()),
    "capitals": (frozenset(), lambda t: t == t.upper()),
    "has": (frozenset({"words"}), lambda t, words: all(_count(w, t) for w in words)),
    "has_not": (frozenset({"words"}), lambda t, words: not any(_count(w, t) for w in words)),
    "times": (frozenset({"word", "relation", "count"}), lambda t, word, relation, count: _compare(_count(word, t), relation, count)),
    "ends": (frozenset({"with"}), lambda t, **k: t.strip().strip('"').lower().endswith(k["with"].strip().lower())),
    "postscript": (frozenset({"marker"}), lambda t, marker: re.search(
        r"p\.\s?p\.\s?s" if marker == "P.P.S" else r"p\.\s?s\.", t, re.IGNORECASE) is not None),
    "json": (frozenset(), _is_json),
}


def valid(expected: Any) -> bool:
    """A list of rules, each with exactly the settings it takes."""
    return isinstance(expected, list) and bool(expected) and all(
        isinstance(r, dict) and r.get("rule") in RULES and set(r) - {"rule"} == RULES[r["rule"]][0] for r in expected)


def broken(expected: list[dict[str, Any]], answer: str) -> list[str]:
    """The rules an answer breaks. An empty answer breaks them all."""
    text = answer.strip()
    return [r["rule"] for r in expected
            if not text or not RULES[r["rule"]][1](text, **{k: v for k, v in r.items() if k != "rule"})]
