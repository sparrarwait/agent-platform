"""Finding the entries an idea touches, a few at a time (decision B279).

Asked over the whole list at once, the Mac's model names three entries nearly every time, and one stray name
fails the answer. A shortlist made by code leaves too many needed entries out. So the model sees every entry,
in groups, chooses within each, and then chooses again among what it chose. "None" is an answer at both.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from agent_platform.evals.replay import Backend
from agent_platform.evals.shortlist import split
from agent_platform.pages import study
from agent_platform.pages.analyse import body

SIZE = 10  # entries in a group
ROOM = 100  # tokens, on top of what a short answer gets
MOST = 3  # names in the answer


def _choose(backend: Backend, system: str, entries: Sequence[tuple[str, str]], idea: str) -> list[str] | None:
    """The names chosen from these entries, or nothing if the reply can't be read."""
    listed = "\n".join(f"- {name}: {text}" for name, text in entries)
    asked = body(system, f"{listed}\n\nThe idea:\n{idea}", False)
    reply = backend.chat(asked | {"max_tokens": asked["max_tokens"] + ROOM})
    try:
        named = study.last_object(reply)["entries"]
        if not isinstance(named, list):
            return None
        known = {name for name, _ in entries}
        found = [n for n in dict.fromkeys(n for n in named if isinstance(n, str)) if n in known]
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None
    return found if found or not named else None


def answer(backend: Backend, group: str, final: str, message: str) -> str:
    """As the one question answered: {"entries": [...]}. Nothing at all if the final choice couldn't be read,
    or a group couldn't and nothing else was chosen, so that silence isn't scored as "none"."""
    entries, idea = split(message)
    chosen: list[str] = []
    unread = False
    for start in range(0, len(entries), SIZE):
        picked = _choose(backend, group, entries[start:start + SIZE], idea)
        unread = unread or picked is None
        chosen += picked or []
    if chosen:
        last = _choose(backend, final, [e for e in entries if e[0] in chosen], idea)
        return "" if last is None else json.dumps({"entries": last[:MOST]})
    return "" if unread or not entries else json.dumps({"entries": []})
