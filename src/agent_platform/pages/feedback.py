"""Comments on the learning area, and what the Mac's model makes of them (decision B328).

The owner comments on a page. Code picks the ideas on the learning list that look closest, and the
model says which of them bear on the comment, what may be missing from the list, and how the page
might change. Code keeps only ids it offered. Nothing changes by itself: the owner copies the draft
into the project.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from agent_platform.pages.analyse import Chat, Unusable, body

QUESTION = "feedback"
MOST_WORDS, MOST_CHANGE, MOST_NAME, MOST_TOKENS = 1000, 500, 80, 500
CLOSEST, MOST_RELATED, MOST_MISSED = 20, 4, 3


def _stems(text: str) -> set[str]:
    """The first five letters of each word, so that "judged" finds "judging". Standard library only."""
    return {w[:5] for w in re.findall(r"[a-z]{3,}", text.lower())}


def closest(words: str, ideas: list[dict[str, str]], most: int = CLOSEST) -> list[dict[str, str]]:
    """The ideas sharing the most with the comment, rare words counting for more, so that the model
    reads a short list."""
    held = [_stems(f"{i['name']}. {i['what']}") for i in ideas]
    seen = Counter(stem for stems in held for stem in stems)
    asked = _stems(words)
    scores = [sum(math.log(len(ideas) / seen[s]) for s in asked & stems) for stems in held]
    return [i for _, i in sorted(zip(scores, ideas, strict=True), key=lambda x: -x[0])][:most]


def _read(text: str, offered: set[str]) -> tuple[list[str], list[str], str]:
    try:
        got = json.loads(text[text.index("{"):text.rindex("}") + 1])
        related = [i for i in dict.fromkeys(got["related"]) if i in offered][:MOST_RELATED]
        missed = [" ".join(m.split())[:MOST_NAME] for m in got["missed"] if isinstance(m, str) and m.strip()][:MOST_MISSED]
        change = " ".join(got["change"].split())[:MOST_CHANGE]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise Unusable(str(exc)) from exc
    if not change:
        raise Unusable("no change was drafted")
    return related, missed, change


def asked(page: str, words: str, ideas: list[dict[str, str]]) -> str:
    """The question as the model reads it, and as the harness cases hold it."""
    listed = "\n".join(f"- {i['id']}: {i['name']}. {i['what']}" for i in ideas)
    return f"Page: {page}\n\nIdeas already on the list:\n{listed}\n\nThe comment:\n{words}"


def suggest(chat: Chat, system: str, page: str, words: str, ideas: list[dict[str, str]],
            said: Callable[[str], None]) -> tuple[list[str], list[str], str]:
    """One question, without reasoning, as the harness asks it. Asked twice at most."""
    for _ in range(2):
        request: dict[str, Any] = body(system, asked(page, words, ideas), False)
        request["max_tokens"] = MOST_TOKENS
        try:
            text = str(chat(request)["choices"][0]["message"]["content"] or "")
            said(text)
            return _read(text.rsplit("</think>", 1)[-1], {i["id"] for i in ideas})
        except (Unusable, KeyError, IndexError, TypeError):
            continue
    raise Unusable("no answer that could be used")
