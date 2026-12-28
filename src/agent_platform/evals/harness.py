"""The one harness: every job's cases, marked by code, three ways side by side (decisions B267 and B274).

    ./scripts/harness.sh                          on the Mac's model, three rounds
    ./scripts/harness.sh --ask                    also write down what Claude hasn't been asked yet

A job brings four things: its cases, the steps that answer one, how an answer is marked, and what happens
when the model is unsure. Each case is then answered with no AI, by the Mac's model, and by Claude. The
steps and the marking are the same for both models. A job that only needs one question for each case is a
file in `config/evals/`, so a new one takes cases and no code:

    version: 1
    system: The instructions.
    unsure: What happens to a case the model can't answer.      # optional
    cases:
      - {id: a-case, prompt: The question., check: equals, expected: yes}

`check` is one of those in agent_platform.models.compare.

Nothing here reaches Claude. Claude's replies are written in a project session, on the plan's usage, and
kept in a file: `--ask` writes the questions it has no reply for, and never the expected answers. A reply
counts only for the very question it was given to. The run records nothing and sends nothing. The questions
go to ~/platform-study/claude-questions.jsonl.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from agent_platform import context
from agent_platform.agents.ops.jobs import ALL_NORMAL
from agent_platform.evals import ops, readers
from agent_platform.evals.replay import Backend, LocalModel, ModelGone
from agent_platform.identity import registry
from agent_platform.models import compare

ROUNDS = 3
CLAUDE = Path("config/claude-answers.jsonl")  # this checkout's, which harness.sh starts in
ASK = Path("platform-study/claude-questions.jsonl")  # in the home folder
NO_ANSWER = "no usable answer"  # how a marker says the model gave nothing code could use
BAR = 7 / 8  # of a job's cases, with the harness, in every round: 14 of the ops agent's 16


@dataclass(frozen=True)
class Job:
    """What a job brings to the harness."""

    name: str
    cases: Sequence
    run: Callable[[Any, Backend], ops.Result]  # the job's steps on one case with this model, and the marking
    code: Callable[[Any], ops.Result] | None = None  # the same case and marking with no AI
    code_adds: bool = False  # whether its results say what code did with the answer
    unsure: str = "nothing acts on it"  # what happens when the model gives nothing usable


@dataclass(frozen=True)
class Tally:
    """One way of answering, over every case once."""

    right: int = 0
    wrong: int = 0
    unsure: int = 0
    not_asked: int = 0

    @property
    def sure(self) -> int:
        return self.right + self.wrong


@dataclass(frozen=True)
class Score:
    name: str
    total: int
    alone: tuple[int, ...]  # passed by the model alone, round by round
    harness: tuple[int, ...]  # and by what the platform does with its answer
    wrong: tuple[tuple[str, int, str], ...]  # case, rounds it failed with the harness, the last reason
    second: tuple[tuple[str, int, str], ...] = ()  # case, rounds it passed on the second answer, which
    local: Tally = Tally()  # every round of the Mac's model added up
    code: Tally | None = None  # None where the job has no way without a model
    claude: Tally = Tally()
    unsure: str = ""

    @property
    def needed(self) -> int:
        return math.ceil(BAR * self.total)

    @property
    def passes(self) -> bool:
        return min(self.harness) >= self.needed


def _reply(words: str) -> dict[str, Any]:
    """In the shape the agents' code expects of a model server."""
    return {"choices": [{"message": {"content": words}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0}}


class NotAsked(ModelGone):
    """Claude has no reply to this question yet. A kind of ModelGone, so that no job marks it as wrong."""

    def __init__(self, key: str, system: str, user: str) -> None:
        super().__init__("not asked")
        self.question = {"key": key, "system": system, "user": user}


class Claude:
    """Claude's replies, kept from a project session, answering where a model would."""

    def __init__(self, path: Path) -> None:
        self.replies: dict[str, str] = {}
        self.asked: dict[str, dict[str, str]] = {}  # what it was asked and couldn't answer
        for line in path.read_text().splitlines() if path.exists() else []:
            if line.strip():
                held = json.loads(line)
                self.replies[held["key"]] = held["reply"]

    def count_tokens(self, system: str, user: str) -> int:
        return (len(system) + len(user)) // 4  # near enough: the limits being tested are the Mac's model's

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        system, user = (m["content"] for m in body["messages"])
        key = hashlib.sha256(json.dumps([system, user]).encode()).hexdigest()[:16]
        if key not in self.replies:
            missing = NotAsked(key, system, user)
            self.asked[key] = missing.question
            raise missing
        return _reply(self.replies[key])


class Silent:
    """No AI: whatever is asked, it says nothing is unusual. What is left is what code does by itself."""

    def count_tokens(self, system: str, user: str) -> int:
        return (len(system) + len(user)) // 4

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        return _reply(ALL_NORMAL)


# --- jobs that are only a file of cases --------------------------------------------------------------


def _answer(case: compare.Case, said: str, suite: compare.Suite, seconds: float) -> ops.Result:
    if not compare.clean(said):
        failed: tuple[str, ...] = (NO_ANSWER,)
    else:
        failed = () if compare.score(case, said) else (f"said {compare.clean(said)[:80]!r}",)
    sha = hashlib.sha256(json.dumps([suite.system, case.prompt, case.check, case.expected], sort_keys=True).encode()).hexdigest()
    return ops.Result(case.id, sha, failed, said[:ops.MOST_ANSWER], seconds)


def file_job(name: str, path: Path) -> Job:
    """A job from a file of cases. With no AI, the commonest right answer is given to every case."""
    data = yaml.safe_load(path.read_text())
    unsure = data.pop("unsure", Job.unsure) if isinstance(data, dict) else Job.unsure
    suite = compare.parse(data)

    def run(case: compare.Case, backend: Backend) -> ops.Result:
        start = time.monotonic()
        body = {"model": "local", "max_tokens": suite.max_tokens, "temperature": 0,
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "system", "content": suite.system}, {"role": "user", "content": case.prompt}]}
        answer = backend.chat(body)
        try:
            said = str(answer["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError):
            said = ""
        return _answer(case, said, suite, round(time.monotonic() - start, 1))

    labels = Counter(c.expected for c in suite.cases if c.check == "equals")
    common = labels.most_common(1)[0][0] if labels else ""

    def code(case: compare.Case) -> ops.Result:
        return _answer(case, common if case.check == "equals" else "", suite, 0)

    return Job(name, suite.cases, run, code if labels else None, unsure=unsure)


# --- the jobs ----------------------------------------------------------------------------------------


def jobs(config: Path, prompts: Path) -> list[Job]:
    """Every job: the agents', which run their own code on a case, then each file of cases."""
    limits = context.load(config / "context.yaml")
    budget = registry.load(config / "agents.yaml").agents["ops"].claude_budget_usd_month
    made = readers.setup(config, prompts)

    def ops_case(case: ops.Case, backend: Backend) -> ops.Result:
        return ops.run_case(case, "local", backend, limits, budget, prompts)

    found = [Job("ops", ops.load(config / "ops-eval.yaml"), ops_case, lambda case: ops_case(case, Silent()), code_adds=True,
                 unsure="the facts go out without the model's words, and only code can stop spending")]
    by_agent: dict[str, list] = {}
    for case in readers.load(config / "readers-eval.yaml"):
        by_agent.setdefault(case.agent, []).append(case)
    found += [Job(agent, cases, lambda case, backend: readers.run_case(case, backend, made), readers.without_a_model,
                  unsure="the item is left out of that week's list") for agent, cases in by_agent.items()]
    files = {"short-questions": config / "model-eval.yaml",
             **{p.stem: p for p in sorted((config / "evals").glob("*.yaml"))}}
    if taken := {j.name for j in found} & set(files):
        raise ops.CaseError(f"a file of cases has the name of a job: {', '.join(sorted(taken))}")
    return found + [file_job(name, path) for name, path in files.items()]


# --- sitting it --------------------------------------------------------------------------------------


def after(job: Job, result: ops.Result) -> tuple[str, ...]:
    """What is wrong once code has had its say. A job with nothing for code to add is marked once."""
    return result.harness if job.code_adds else result.failed


def tally(job: Job, run: Callable[[Any], ops.Result]) -> Tally:
    counts: Counter[str] = Counter()
    for case in job.cases:
        try:
            failed = after(job, run(case))
        except NotAsked:
            counts["not_asked"] += 1
            continue
        counts["right" if not failed else "unsure" if failed[0].startswith(NO_ANSWER) else "wrong"] += 1
    return Tally(**counts)


def sit(job: Job, backend: Backend, rounds: int, claude: Claude, said: Callable[[str], None]) -> Score:
    alone, harness, wrong, second, counts = [], [], {}, {}, Counter()
    for number in range(1, rounds + 1):
        results = [job.run(case, backend) for case in job.cases]
        alone.append(sum(not r.failed for r in results))
        harness.append(sum(not after(job, r) for r in results))
        for result in results:
            failed = after(job, result)
            counts["right" if not failed else "unsure" if failed[0].startswith(NO_ANSWER) else "wrong"] += 1
            if result.second:
                second[result.id] = (second.get(result.id, (0, ""))[0] + 1, result.second)
            if failed:
                wrong[result.id] = (wrong.get(result.id, (0, ""))[0] + 1, "; ".join(failed))
        said(f"  {job.name} round {number}: {harness[-1]} of {len(results)}")
    return Score(job.name, len(job.cases), tuple(alone), tuple(harness),
                 tuple((case, times, why) for case, (times, why) in wrong.items()),
                 tuple((case, times, which) for case, (times, which) in second.items()),
                 Tally(**counts), tally(job, job.code) if job.code else None,
                 tally(job, lambda case: job.run(case, claude)), job.unsure)


def _right(t: Tally | None, total: int) -> str:
    if t is None:
        return "no way"
    if t.not_asked == total:
        return "not asked"
    return f"{t.right} of {total}" + (f" ({t.not_asked} not asked)" if t.not_asked else "")


def _sure(t: Tally | None) -> str:
    """Right of those it was sure about, and how much of what it was asked that was (B276)."""
    return f"{t.right} of {t.sure}, sure of {t.sure / (t.sure + t.unsure):.0%}" if t and t.sure else "-"


def table(rows: Sequence[Sequence[str]]) -> list[str]:
    widths = [max(len(row[n]) for row in rows) for n in range(len(rows[0]))]
    return ["  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in rows]


def report(model: str, scores: Sequence[Score], rounds: int) -> str:
    lines = [f"Harness test of {model}, {rounds} rounds", "", "Cases right:"]
    lines += table([("job", "no AI", "Mac's model, each round", "Claude"),
                    *((s.name, _right(s.code, s.total), f"{', '.join(map(str, s.harness))} of {s.total}",
                       _right(s.claude, s.total)) for s in scores)])
    lines += ["", "Right when sure, and how much it was sure about (it gave an answer code could use):"]
    lines += table([("job", "no AI", "Mac's model, all rounds", "Claude"),
                    *((s.name, _sure(s.code), _sure(s.local), _sure(s.claude)) for s in scores)])
    lines.append("")
    for s in scores:
        lines.append(f"{'PASS' if s.passes else 'not yet'}  {s.name}: {', '.join(map(str, s.harness))} of {s.total} "
                     f"(needs {s.needed} every round; model alone {', '.join(map(str, s.alone))})")
        lines += [f"    {case} wrong {times} of {rounds}: {why}" for case, times, why in s.wrong]
        lines += [f"    {case} passed {times} of {rounds} only by the second accepted answer, {which}"
                  for case, times, which in s.second]
        if s.local.unsure:
            lines.append(f"    unsure {s.local.unsure} times. Then {s.unsure}.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="every job's cases, with no AI, the Mac's model and Claude")
    parser.add_argument("--config", type=Path, default=Path("config"))
    parser.add_argument("--prompts", type=Path, default=Path("prompts"))
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--job", action="append", help="only this job; may be given more than once")
    parser.add_argument("--ask", action="store_true", help=f"write the questions Claude has no reply for to ~/{ASK}")
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error("at least one round")
    try:
        backend = LocalModel(args.base_url, timeout=900)
        chosen = [j for j in jobs(args.config, args.prompts) if not args.job or j.name in args.job]
        if not chosen:
            parser.error("no job of that name")
        claude = Claude(CLAUDE)
        model = backend.weights()
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} started; this takes a while", flush=True)
        scores = [sit(job, backend, args.rounds, claude, lambda line: print(line, flush=True)) for job in chosen]
        if args.ask:
            asked = Path.home() / ASK
            asked.parent.mkdir(parents=True, exist_ok=True)
            asked.write_text("".join(json.dumps(q, ensure_ascii=False) + "\n" for q in claude.asked.values()))
    except (ops.CaseError, compare.SuiteError, ModelGone, OSError, KeyError, ValueError) as exc:
        print(f"FAIL  not scored: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("\n" + report(model, scores, args.rounds))
    return 0


if __name__ == "__main__":
    sys.exit(main())
