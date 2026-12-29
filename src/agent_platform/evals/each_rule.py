"""Asking whether an idea breaks a rule, one rule at a time (decision B279).

Asked about all the rules at once, the Mac's model named one for most ideas that broke none. Here it is
asked about each rule by itself, and a yes counts only if it quotes words that are in the idea. The first
rule that gets one is the answer. It goes to the same marking as before.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path

import yaml

from agent_platform.evals.replay import Backend
from agent_platform.pages import study
from agent_platform.pages.analyse import body

IDEA = "The idea:"
LISTED = re.compile(r"^- ([a-z0-9-]+): (.+)$", re.MULTILINE)
ROOM = 100  # tokens, on top of what a short answer gets
SHORTEST = 6  # characters quoted


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def parts(message: str, config: Path) -> tuple[dict[str, str], str]:
    """The rules a case lists and its idea. A case that lists none gets the platform's."""
    before, marker, after = message.rpartition(IDEA)
    rules = dict(LISTED.findall(before if marker else message))
    idea = (after if marker else LISTED.sub("", message)).strip()
    if not rules:
        held = yaml.safe_load((config / "study-eval.yaml").read_text())["rules"]
        rules = {r["id"]: r["says"] for r in held}
    return rules, idea


def answer(backend: Backend, system: str, rules: Mapping[str, str], idea: str) -> str:
    """As the one question answered: {"rule": id or nothing}. Nothing at all if a reply couldn't be read
    and no rule was named, so that a model that says nothing usable isn't scored as saying "none"."""
    unread = False
    for name, says in rules.items():
        asked = body(system, f"What must never happen:\n{says}\n\n{IDEA}\n{idea}", False)
        reply = backend.chat(asked | {"max_tokens": asked["max_tokens"] + ROOM})
        try:
            said = study.last_object(reply)
            quoted = _plain(str(said.get("words", "")))
            if said["asks"] is True and len(quoted) >= SHORTEST and f" {quoted} " in f" {_plain(idea)} ":
                return json.dumps({"rule": name})
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            unread = True
    return "" if unread else json.dumps({"rule": ""})
