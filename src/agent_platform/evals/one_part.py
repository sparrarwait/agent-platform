"""Answering from a domain's file one part at a time, as a job in the harness (decision B278).

    ./scripts/harness.sh --job domain-questions --rounds 1

Shown the whole file, the Mac's model said "I don't know" to six questions the file answers (B273). Here the
model first names the parts that could hold the answer, code adds the closest by their words, and the model
is asked about each of those by itself. The first that answers is the answer. If none does, it doesn't know.

Code checks that the part holds the answer. Claude marks the wording (B276). A "don't know" where the file
has the answer counts as unsure, not wrong.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_platform.evals import harness, ops, private, questions
from agent_platform.evals.replay import Backend
from agent_platform.pages import domain, study
from agent_platform.pages.analyse import body

NAME = "domain-questions"
SETS = ("gateway-questions.yaml", "domain-questions.yaml")  # the second is held back
LOCAL_NAME = "local-model-questions"  # the same job on a file that explains its own domain (B278)
LOCAL_SETS = ("local-model-questions.yaml", "local-model-questions-held.yaml")
MOST_PICKED, MOST_CLOSEST = 3, 3
CUT = 0.09  # for the look-up with no AI. The best on the first 20, so not tuned to the held-back ones
ROOM = 100  # tokens, on top of what a short answer gets


@dataclass(frozen=True)
class Question:
    id: str
    message: str
    parts: tuple[str, ...]
    expected: list[str]
    hidden: bool = False


def cases(config: Path, known: Mapping[str, str], sets: tuple[str, str] = SETS) -> tuple[Question, ...]:
    made = [Question(q["id"], q["text"], tuple(q["parts"]), [q["expect"]] if q["expect"] else [], hidden=name == sets[1])
            for name in sets for q in questions.load(config / name, known)]
    if len({q.id for q in made}) != len(made):
        raise ops.CaseError("two questions share an id")
    return tuple(made)


def _ask(backend: Backend, system: str, user: str, read: Any) -> Any:
    """One short question, without reasoning. Nothing usable reads as nothing."""
    asked = body(system, user, False)
    answer = backend.chat(asked | {"max_tokens": asked["max_tokens"] + ROOM})
    try:
        return read(study.last_object(answer))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None


def candidates(backend: Backend, prompt: str, question: str, known: Mapping[str, str]) -> list[str]:
    file = "\n\n".join(f"[{key}] {text}" for key, text in known.items())
    picked = _ask(backend, prompt, f"The file:\n{file}\n\nThe question:\n{question}",
                  lambda a: [str(p).strip().strip("[]") for p in a["parts"]]) or []
    scores = domain.alike(question, list(known.values()))
    closest = [key for key, _ in sorted(zip(known, scores, strict=True), key=lambda pair: -pair[1])]
    return list(dict.fromkeys([*[p for p in picked if p in known][:MOST_PICKED], *closest[:MOST_CLOSEST]]))


def answer(backend: Backend, pick: str, one: str, question: str, known: Mapping[str, str]) -> tuple[str, str]:
    """The part that answers and what it says, or nothing for both."""
    return first(backend, one, question, [(part, known[part]) for part in candidates(backend, pick, question, known)])


def first(backend: Backend, one: str, question: str, pieces: Iterable[tuple[str, str]]) -> tuple[str, str]:
    """Each piece is asked about by itself, and the first that answers is the answer."""
    def read(a: Mapping[str, Any]) -> str:
        return " ".join(str(a["answer"]).split()) if a["answers"] is True else ""

    for part, text in pieces:
        if said := _ask(backend, one, f"The part:\n{text}\n\nThe question:\n{question}", read):
            return part, said[:600]
    return "", ""


def mark(case: Question, part: str, said: str, seconds: float, marks: private.Marks,
         prompts: tuple[str, str, str], *, wording: bool) -> ops.Result:
    """Code checks the part. Claude marks the wording, against the prompts' third: its checklist."""
    pick, one, rubric = prompts
    if not case.parts:
        failed: tuple[str, ...] = (f"answered from {part} what the file doesn't say",) if part else ()
    elif not part:
        failed = (f"{private.NO_ANSWER}: said it didn't know",)
    elif part not in case.parts:
        failed = (f"answered from the wrong part, {part}",)
    else:
        failed = marks.judge(rubric, case, said) if wording else ()
    sha = hashlib.sha256(json.dumps([pick, one, case.message, case.parts]).encode()).hexdigest()
    return ops.Result(case.id, sha, failed, said[:ops.MOST_ANSWER], seconds)


def job(root: Path, prompts: Path, marks: private.Marks, domain_name: str = "gateway") -> harness.Job:
    own = domain_name != "gateway"  # the Gateway's file is read with its learning page; a newer file explains itself
    known = questions.file_parts(root, domain_name) if own else questions.parts(root)
    name, sets = (LOCAL_NAME, LOCAL_SETS) if own else (NAME, SETS)
    pick, one, rubric = ((prompts / p).read_text().strip() for p in ("trial/pick.md", "trial/one-part.md", "marking/answer.md"))

    def result(case: Question, part: str, said: str, seconds: float, *, wording: bool) -> ops.Result:
        return mark(case, part, said, seconds, marks, (pick, one, rubric), wording=wording)

    def run(case: Question, backend: Backend) -> ops.Result:
        start = time.monotonic()
        part, said = answer(backend, pick, one, case.message, known)
        return result(case, part, said, round(time.monotonic() - start, 1), wording=True)

    def code(case: Question) -> ops.Result:
        """The closest part by its words. It writes nothing, so there is no wording to mark."""
        part, score = questions.closest(case.message, known)
        return result(case, part if score >= CUT else "", "", 0, wording=False)

    every = cases(root / "config", known, sets)
    return harness.Job(name, every, run,
                       harness.Loop(f"a question about the {'Local model and harness' if own else 'Gateway'} domain", "the part named must hold the answer, and Claude marks the wording",
                                    1, "it says it doesn't know, and the question is yours to put on the roadmap"),
                       code, hidden=frozenset(c.id for c in every if c.hidden), only_when_named=True)
