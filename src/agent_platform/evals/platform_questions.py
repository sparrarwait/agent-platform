"""The model retest: questions about all nine domain files (decision B280), shown in three sizes (B376).

    python -m agent_platform.evals.platform_questions --config D --prompts P --base-url U --out F

`host/model_trial.py retest` runs this once for each model. Every reply is kept in the folder, so a run that
stops carries on where it was. The written answers Claude has to mark are left there too.

    line   one line of the file at a time, as B278 has it
    group  the same lines, each with the rest of its group: all that is said of one part, or a few decisions
    file   the whole file at once

The sizes are compared on what the answer says, wherever it was read. A line also has B280's own score, where an
answer from the wrong line is wrong.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

from agent_platform.evals import harness, one_part, ops, private, questions
from agent_platform.evals.replay import Backend, LocalModel, ModelGone

QUESTIONS = "platform-questions.yaml"
OWN = "local-model"  # its 40 questions are in their own two files
BAR = harness.BAR  # seven in eight, as every job (B267)
DONE = "result.txt"
SAT = "sat.jsonl"  # what became of each question at each size, with the key of the answer to mark
SIZES = ("line", "group", "file")
PROMPTS = ("trial/pick.md", "trial/one-part.md", "marking/answer.md", "trial/piece.md")
PART = re.compile(r"(?:does|not|fails|code)-(.+)")
FEW = 5  # decisions in a group, which have no part of their own to sit with


class Kept:
    """A model whose replies are kept, so that a question is never put to it twice."""

    def __init__(self, backend: Backend, path: Path) -> None:
        self.backend, self.path, self.held = backend, path, {}
        for line in path.read_text().splitlines() if path.exists() else []:
            try:
                row = json.loads(line)
                self.held[row["key"]] = row["reply"]
            except (ValueError, KeyError, TypeError):
                continue  # a line cut short by a stop is asked again

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        key = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        if key not in self.held:
            self.held[key] = self.backend.chat(body)
            with self.path.open("a") as out:
                out.write("\n" + json.dumps({"key": key, "reply": self.held[key]}))
        return self.held[key]


def cases(root: Path) -> list[tuple[str, dict[str, str], one_part.Question]]:
    """Every question, with its domain and that domain's parts."""
    config = root / "config"
    held = dict(yaml.safe_load((config / QUESTIONS).read_text())["domains"])
    made = []
    for name, asked in {OWN: None, **held}.items():
        known = questions.file_parts(root, name)
        if asked is None:
            found = one_part.cases(config, known, one_part.LOCAL_SETS)
        else:
            if unknown := {p for q in asked for p in q["parts"]} - set(known):
                raise ops.CaseError(f"{name}'s questions name no real part: {', '.join(sorted(unknown))}")
            found = tuple(one_part.Question(q["id"], q["question"], tuple(q["parts"]), [q["expect"]] if q["expect"] else [])
                          for q in asked)
        made += [(name, known, case) for case in found]
    if len({case.id for _, _, case in made}) != len(made):
        raise ops.CaseError("two questions share an id")
    return made


def groups(known: Mapping[str, str]) -> list[list[str]]:
    """Every line of a file in one group, so that what a part does and doesn't do are read together."""
    held: dict[str, list[str]] = {}
    seen: Counter[str] = Counter()
    for key in known:
        kind = key.split("-", 1)[0]
        if part := PART.fullmatch(key):
            name = f"part {part[1]}"
        elif kind in ("decision", "past"):
            name = f"{kind} {seen[kind] // FEW}"
            seen[kind] += 1
        else:
            name = "depends" if kind == "depends" else "purpose"
        held.setdefault(name, []).append(key)
    return list(held.values())


def answers(backend: Backend, words: tuple[str, ...], question: str, known: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """For each size, the line or the first line of the group that answered, and what the model said."""
    pick, one, _, piece = words
    chosen = one_part.candidates(backend, pick, question, known)
    sets = groups(known)
    # In the order their lines were chosen, each group once.
    near = [s for _, s in sorted((min(chosen.index(k) for k in s if k in chosen), s) for s in sets if set(s) & set(chosen))]

    def text(keys: list[str]) -> str:
        return "\n".join(known[k] for k in keys)

    return {"line": one_part.first(backend, one, question, [(k, known[k]) for k in chosen]),
            "group": one_part.first(backend, piece, question, [(s[0], text(s)) for s in near]),
            "file": one_part.first(backend, piece, question, [("file", "\n\n".join(text(s) for s in sets))])}


def judge(case: one_part.Question, said: str, marks: private.Marks, rubric: str) -> tuple[str, ...]:
    """What is wrong with an answer, wherever it was read."""
    if not said:
        return (f"{private.NO_ANSWER}: said it didn't know",) if case.parts else ()
    return marks.judge(rubric, case, said) if case.parts else ("answered what the file doesn't say",)


def sit(root: Path, prompts: Path, backend: Backend, out: Path, say: Callable[[str], None]) -> str:
    """Put every question to this model at each size, and say how each did."""
    marks = private.Marks(out)
    words = tuple((prompts / p).read_text().strip() for p in PROMPTS)
    every, kept = cases(root), Kept(backend, out / "replies.jsonl")
    counts: dict[str, Counter[str]] = {}
    sat, start = [], time.monotonic()
    for number, (name, known, case) in enumerate(every, 1):
        for size, (part, said) in answers(kept, words, case.message, known).items():
            failed = judge(case, said, marks, words[2])
            found = {size: harness.mark_of(failed)}
            if size == "line":
                found["line, B280"] = harness.mark_of(one_part.mark(case, part, said, 0, marks, words[:3], wording=True).failed)
            for row, mark in found.items():
                counts.setdefault(row, Counter())[mark] += 1
            sat.append({"size": size, "domain": name, "id": case.id, "part": part, "mark": found,
                        "key": marks.key(words[2], case, said) if said and case.parts else ""})
        if number % 10 == 0:
            say(f"    {number} of {len(every)}")
            marks.write()  # so that a run that stops keeps them
    marks.write()
    (out / SAT).write_text("".join(json.dumps(row) + "\n" for row in sat))
    need = -int(-BAR * len(every) // 1)
    lines = [f"RETEST  {row}: right {c['right']}, to mark {c['unmarked']}, wrong {c['wrong']}, didn't know {c['unsure']}, "
             f"of {len(every)} (pass {need})" for row, c in counts.items()]
    lines.append(f"RETEST  {(time.monotonic() - start) / 60:.0f} min this run")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.evals.platform_questions", description=__doc__.splitlines()[0])
    for name in ("config", "prompts", "out"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args(argv)
    try:
        args.out.mkdir(parents=True, exist_ok=True)
        backend = LocalModel(args.base_url, timeout=900)
        text = sit(args.config.resolve().parent, args.prompts, backend, args.out, lambda line: print(line, flush=True))
        (args.out / DONE).write_text(text + "\n")
    except (ops.CaseError, ModelGone, OSError, KeyError, ValueError) as exc:
        print(f"FAIL  not scored: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
