"""Cases made from the owner's own words, kept out of this repository (decisions B275 and B276).

The folder holds `cases.json`, and the harness adds its jobs when the file is there:

    {"version": 1, "jobs": {"restate-objectives": {
        "system": "trial/objectives.md",       the job's prompt, in prompts/
        "rubric": "marking/objectives.md",     only for a job whose answers Claude marks
        "max_tokens": 500, "loop": {...},
        "cases": [{"id": "a-case", "message": "...", "check": "marked", "expected": ["..."], "hidden": false}]}}}

`check` is one of those in agent_platform.models.compare, or:

    entries   the answer names entries: every `must` one, and nothing outside `must` and `may`
    marked    a written answer, which Claude marks against the points in `expected`

Claude marks in a project session, as it answers (B274): an answer with no mark is written to `to-mark.jsonl`,
and the marks come back in `marks.jsonl` as {"key", "passed", "why"}. A mark counts only for the very answer it
was given to. A `hidden` case is one that whoever words the model's prompts must not read, so the report
counts it and never says which it was.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from agent_platform.evals import each_rule, ops
from agent_platform.evals.replay import Backend
from agent_platform.models import compare

CASES, MARKS, TO_MARK, REPLIES = "cases.json", "marks.jsonl", "to-mark.jsonl", "claude-answers.jsonl"
NO_ANSWER = "no usable answer"
NOT_MARKED = "waiting for Claude's mark"
MOST_ENTRIES = 3  # as the prompt for finding asks
LINE = re.compile(r"^- ([a-z0-9-]+): (.+)$", re.MULTILINE)  # an entry, as a case's message lists it
ONE_AT_A_TIME = "broken-rule"  # the job that asks about each rule by itself (B279)
IN_GROUPS = "find-related"  # and the one that asks about the entries a few at a time


@dataclass(frozen=True)
class Case:
    id: str
    message: str
    check: str
    expected: Any
    hidden: bool = False


@dataclass(frozen=True)
class Found:
    """One job from the folder, in the pieces the harness makes a job of."""

    name: str
    cases: tuple[Case, ...]
    run: Callable[[Case, Backend], ops.Result]
    code: Callable[[Case], ops.Result] | None  # with no AI
    loop: dict[str, Any]
    apart: Callable[[Sequence[ops.Result]], str] | None = None  # counts the total hides, reported beside it


class Marks:
    """Claude's marks so far, and the answers still waiting for one."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.given: dict[str, dict[str, Any]] = {}
        self.pending: dict[str, dict[str, Any]] = {}
        path = folder / MARKS
        for line in path.read_text().splitlines() if path.exists() else []:
            if line.strip():
                mark = json.loads(line)
                if type(mark.get("passed")) is not bool:
                    raise ops.CaseError(f"{MARKS}: a mark needs passed, true or false")
                self.given[mark["key"]] = mark

    @staticmethod
    def key(rubric: str, case: Case, answer: str) -> str:
        return hashlib.sha256(json.dumps([rubric, case.message, case.expected, answer]).encode()).hexdigest()[:16]

    def judge(self, rubric: str, case: Case, answer: str) -> tuple[str, ...]:
        """What is wrong with a written answer, by the mark it was given."""
        key = self.key(rubric, case, answer)
        if key not in self.given:
            self.pending[key] = {"key": key, "rubric": rubric, "message": case.message, "points": case.expected, "answer": answer}
            wrong = [NOT_MARKED]
        else:
            mark = self.given[key]
            wrong = [] if mark["passed"] else [f"Claude marked it wrong: {mark.get('why', '')}"[:200]]
        return tuple(wrong)

    def write(self) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / TO_MARK
        path.write_text("".join(json.dumps(q, ensure_ascii=False) + "\n" for q in self.pending.values()))
        return path


def _named(said: str) -> list[str] | None:
    """The entries an answer names, or nothing where it can't be read."""
    try:
        got = json.loads(compare.clean(said))["entries"]
    except (ValueError, KeyError, TypeError):
        return None
    return got if isinstance(got, list) and all(isinstance(e, str) for e in got) else None


def _entries(expected: dict[str, list[str]], said: str) -> tuple[str, ...]:
    got = _named(said)
    if got is None:
        wrong = [NO_ANSWER]
    else:
        must, may = set(expected["must"]), set(expected["may"])
        right = must <= set(got) <= must | may and len(got) <= MOST_ENTRIES
        wrong = [] if right else [f"named {', '.join(got) or 'nothing'}"[:200]]
    return tuple(wrong)


def words(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z]{4,}", text.lower())}


def _alarms(breaks: dict[str, str], results: Sequence[ops.Result]) -> str:
    """Where most cases break nothing, the total hides whether any break is seen (B279)."""
    def rule(said: str) -> str:
        try:
            return str(json.loads(compare.clean(said))["rule"] or "")
        except (ValueError, KeyError, TypeError):
            return ""

    pairs = [(breaks[r.id], rule(r.answer)) for r in results]
    return (f"real breaks caught {sum(bool(want) and got == want for want, got in pairs)} of {sum(bool(want) for want, _ in pairs)}, "
            f"false alarms {sum(not want and bool(got) for want, got in pairs)} of {sum(not want for want, _ in pairs)}")


def _strays(expected: dict[str, dict[str, list[str]]], results: Sequence[ops.Result]) -> str:
    """Which half fails: finding what is needed, or keeping the rest out."""
    found = needed = stray = named = 0
    for r in results:
        must, may, got = set(expected[r.id]["must"]), set(expected[r.id]["may"]), set(_named(r.answer) or [])
        found, needed = found + len(must & got), needed + len(must)
        stray, named = stray + len(got - must - may), named + len(got)
    return f"needed entries found {found} of {needed}, stray names {stray} of {named} named"


def closest_by_words(message: str) -> str:
    """No AI for finding: the one entry, of those listed in the message, that shares the most words with it."""
    entries = LINE.findall(message)
    asked = words(message.rsplit("\n\n", 1)[-1])
    best = max(entries, key=lambda e: len(asked & words(e[1])), default=None)
    found = [best[0]] if best and asked & words(best[1]) else []
    return json.dumps({"entries": found})


def _case(name: str, raw: Any) -> Case:
    if not isinstance(raw, dict) or set(raw) - {"hidden"} != {"id", "message", "check", "expected"}:
        raise ops.CaseError(f"{name}: each case needs id, message, check and expected, and may have hidden")
    case = Case(**raw)
    e = case.expected
    if case.check == "entries":
        ok = isinstance(e, dict) and set(e) == {"must", "may"} and all(isinstance(v, list) for v in e.values())
    elif case.check == "marked":
        ok = isinstance(e, list) and bool(e) and all(isinstance(p, str) and p for p in e)
    else:
        ok = case.check in compare.CHECKS
    if not ok:
        raise ops.CaseError(f"{name}, {case.id}: unknown check or an expected answer of the wrong shape")
    return case


def _job(name: str, data: dict[str, Any], prompts: Path, marks: Marks) -> Found:
    system = (prompts / data["system"]).read_text().strip()
    rubric = (prompts / data["rubric"]).read_text().strip() if "rubric" in data else ""
    cases = tuple(_case(name, raw) for raw in data["cases"])
    if len({c.id for c in cases}) != len(cases) or not cases:
        raise ops.CaseError(f"{name}: needs cases, each with its own id")
    if not rubric and any(c.check == "marked" for c in cases):
        raise ops.CaseError(f"{name}: a marked case needs the job's rubric")

    def result(case: Case, said: str, seconds: float) -> ops.Result:
        if not compare.clean(said):
            failed: tuple[str, ...] = (NO_ANSWER,)
        elif case.check == "marked":
            failed = marks.judge(rubric, case, compare.clean(said)[:ops.MOST_ANSWER * 2])
        elif case.check == "entries":
            failed = _entries(case.expected, said)
        else:
            right = compare.score(compare.Case(case.id, case.message, case.check, case.expected), said)
            failed = () if right else (f"said {compare.clean(said)[:80]!r}",)
        sha = hashlib.sha256(json.dumps([one or group + system, case.message, case.check, case.expected], sort_keys=True).encode()).hexdigest()
        return ops.Result(case.id, sha, failed, said[:ops.MOST_ANSWER], seconds)

    one = (prompts / "study/one-rule.md").read_text().strip() if name == ONE_AT_A_TIME else ""
    group = (prompts / "study/find-group.md").read_text().strip() if name == IN_GROUPS else ""

    def run(case: Case, backend: Backend) -> ops.Result:
        start = time.monotonic()
        if one:
            said = each_rule.answer(backend, one, *each_rule.parts(case.message, prompts.parent / "config"))
            return result(case, said, round(time.monotonic() - start, 1))
        if group:
            from agent_platform.evals import in_groups  # it reads an entry's line as this module does

            said = in_groups.answer(backend, group, system, case.message)
            return result(case, said, round(time.monotonic() - start, 1))
        answer = backend.chat({"model": "local", "max_tokens": data["max_tokens"], "temperature": 0,
                               "chat_template_kwargs": {"enable_thinking": False},
                               "messages": [{"role": "system", "content": system}, {"role": "user", "content": case.message}]})
        try:
            said = str(answer["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError):
            said = ""
        return result(case, said, round(time.monotonic() - start, 1))

    # With no AI: code looks words up for finding, and elsewhere gives the commonest right answer to every case.
    fixed = [json.dumps(c.expected, sort_keys=True) for c in cases if c.check == "json"]
    common = max(set(fixed), key=fixed.count) if fixed else ""

    def code(case: Case) -> ops.Result:
        return result(case, closest_by_words(case.message) if case.check == "entries" else common, 0)

    can = bool(fixed) or any(c.check == "entries" for c in cases)
    apart = None
    if one:
        apart = partial(_alarms, {c.id: str(c.expected.get("rule") or "") for c in cases})
    elif group:
        apart = partial(_strays, {c.id: c.expected for c in cases})
    return Found(name, cases, run, code if can else None, data["loop"], apart)


def load(folder: Path, prompts: Path) -> tuple[list[Found], Marks]:
    """The folder's jobs, none where it has no case file."""
    marks = Marks(folder)
    path = folder / CASES
    if not path.exists():
        return [], marks
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("jobs"), dict):
        raise ops.CaseError(f"{CASES} needs version 1 and jobs")
    try:
        return [_job(name, job, prompts, marks) for name, job in data["jobs"].items()], marks
    except (KeyError, TypeError) as exc:
        raise ops.CaseError(f"{CASES}: a job lacks a field: {exc}") from None
