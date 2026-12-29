"""The model retest: questions about all nine domain files, asked about one part at a time (decision B280).

    python -m agent_platform.evals.platform_questions --config D --prompts P --base-url U --out F

`host/model_trial.py retest` runs this once for each model. Every reply is kept in the folder, so a run that
stops carries on where it was. The written answers Claude has to mark are left there too.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from agent_platform.evals import harness, one_part, ops, private, questions
from agent_platform.evals.replay import Backend, LocalModel, ModelGone

QUESTIONS = "platform-questions.yaml"
OWN = "local-model"  # its 40 questions are in their own two files
BAR = harness.BAR  # seven in eight, as every job (B267)
DONE = "result.txt"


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


def sit(root: Path, prompts: Path, backend: Backend, out: Path, say: Callable[[str], None]) -> str:
    """Put every question to this model. The last line of what comes back is the score."""
    marks = private.Marks(out)
    words = tuple((prompts / p).read_text().strip() for p in ("trial/pick.md", "trial/one-part.md", "marking/answer.md"))
    every, kept = cases(root), Kept(backend, out / "replies.jsonl")
    counts: dict[str, Counter[str]] = {}
    code, start = 0, time.monotonic()
    for number, (name, known, case) in enumerate(every, 1):
        part, said = one_part.answer(kept, words[0], words[1], case.message, known)
        result = one_part.mark(case, part, said, 0, marks, words, wording=True)
        counts.setdefault(name, Counter())[harness.mark_of(result.failed)] += 1
        closest, score = questions.closest(case.message, known)
        code += not one_part.mark(case, closest if score >= one_part.CUT else "", "", 0, marks, words, wording=False).failed
        if number % 10 == 0:
            say(f"    {number} of {len(every)}")
            marks.write()  # so that a run that stops keeps them
    marks.write()
    total = sum(counts.values(), Counter())
    need = -int(-BAR * len(every) // 1)
    rows = [("domain", "right", "to mark", "wrong part", "didn't know")]
    rows += [(name, *(str(c[k]) for k in ("right", "unmarked", "wrong", "unsure"))) for name, c in counts.items()]
    lines = harness.table(rows)
    lines.append(f"RETEST  right {total['right']}, to mark {total['unmarked']}, wrong {total['wrong']}, didn't know "
                 f"{total['unsure']}, of {len(every)} (pass {need}; code alone {code}), "
                 f"{(time.monotonic() - start) / 60:.0f} min this run")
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
