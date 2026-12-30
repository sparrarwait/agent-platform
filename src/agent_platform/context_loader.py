"""The one way a question about a domain reaches the local model (decision B377).

    piece = load(root, "gateway")
    answer = ask(chat, prompt, "Can an agent open any website?", piece)

It shows the whole of one domain's file, in the words the retest used (B376), so the retest's scores hold for it.
The caller names the domain: picking it by the question's words was right for only 68 of the retest's 102 questions.
Where the file and the platform's own records disagree, the records win.

An answer is one of three things, kept apart because each has a different remedy:

    answered   check it against the file
    not found  the model saw no answer. Perhaps the file lacks it, or the model missed it
    unusable   the reply couldn't be read. This says nothing about the file

`record` says what the model was shown, by fingerprint, so an answer can be traced to its version of the file.
Nothing live uses this yet. An agent that does calls it through the gateway, under its own limits (B113).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_platform import domain_files
from agent_platform.pages import study
from agent_platform.pages.analyse import body

PROMPT = "trial/piece.md"
ROOM = 100  # tokens, on top of what a short answer gets
MOST = 600  # characters of an answer
ANSWERED, NOT_FOUND, UNUSABLE = "answered", "not found", "unusable"

Chat = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class Piece:
    domain: str
    name: str
    text: str
    corrected: tuple[str, ...] = ()


@dataclass(frozen=True)
class Answer:
    state: str
    text: str
    record: dict[str, Any] = field(default_factory=dict)


def load(root: Path, domain: str) -> Piece:
    names = sorted(f.stem for f in (root / "config/domains").glob("*.yaml"))
    if domain not in names:  # also keeps a name from outside from reaching any other file
        raise ValueError(f"no domain called {domain!r}. There are: {', '.join(names)}")
    held = domain_files.read(root, domain)
    text, corrected = domain_files.whole(domain_files.lines(held)), tuple(domain_files.corrections(root, held))
    if corrected:
        text = "These are newer, and right where the rest differs:\n" + "\n".join(corrected) + f"\n\n{text}"
    return Piece(domain, held["name"], text, corrected)


def asked(prompt: str, text: str, question: str) -> dict[str, Any]:
    """The question as it is sent, without reasoning."""
    made = body(prompt, f"The part:\n{text}\n\nThe question:\n{question}", False)
    return made | {"max_tokens": made["max_tokens"] + ROOM}


def said(reply: Mapping[str, Any]) -> str | None:
    """The answer. Empty if the model saw none, and None if its reply can't be used."""
    try:
        found = study.last_object(dict(reply))
        if found["answers"] is False:
            return ""
        words = " ".join(str(found["answer"] or "").split())[:MOST]
        return words if found["answers"] is True and words else None
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None


def ask(chat: Chat, prompt: str, question: str, piece: Piece) -> Answer:
    """One question about one domain. A model that can't be reached raises, as `chat` does."""
    words = said(chat(asked(prompt, piece.text, question)))
    state = UNUSABLE if words is None else ANSWERED if words else NOT_FOUND
    text = words or {NOT_FOUND: f"{piece.name}: I couldn't find that in its file.",
                     UNUSABLE: "The model's reply couldn't be read, so this isn't an answer."}[state]
    return Answer(state, text, {"domain": piece.domain, "state": state, "corrected": list(piece.corrected),
                                "text_sha256": hashlib.sha256(piece.text.encode()).hexdigest(),
                                "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()})
