"""The shared harness test: every job's cases, several times over, against one bar (decision B267).

One run swings by a case or two with the same model and words, so a job passes only if every round
reaches the bar. Any model that answers where the Mac's model does can sit it. It records nothing.

    ./scripts/harness.sh
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agent_platform import context
from agent_platform.evals import analyse, ops, readers
from agent_platform.evals.replay import LocalModel, ModelGone
from agent_platform.identity import registry
from agent_platform.pages import analyse as analyse_job

ROUNDS = 3
BAR = 7 / 8  # of a job's cases, with the harness, in every round: 14 of the ops agent's 16


@dataclass(frozen=True)
class Job:
    """What a job brings to the harness: its cases, and how to run and mark one."""

    name: str
    cases: Sequence
    run: Callable[..., ops.Result]
    code_adds: bool = False  # whether its results say what code did with the answer


@dataclass(frozen=True)
class Score:
    name: str
    total: int
    alone: tuple[int, ...]  # passed by the model alone, round by round
    harness: tuple[int, ...]  # and by what the platform does with its answer
    wrong: tuple[tuple[str, int, str], ...]  # case, rounds it failed with the harness, the last reason
    second: tuple[tuple[str, int, str], ...] = ()  # case, rounds it passed on the second answer, which

    @property
    def needed(self) -> int:
        return math.ceil(BAR * self.total)

    @property
    def passes(self) -> bool:
        return min(self.harness) >= self.needed


def jobs(config: Path, prompts: Path, backend: LocalModel, roadmap: Path | None = None) -> list[Job]:
    """The jobs the harness holds. A new one is added here, with its case file."""
    limits = context.load(config / "context.yaml")
    budget = registry.load(config / "agents.yaml").agents["ops"].claude_budget_usd_month
    made = readers.setup(config, prompts)
    found = [Job("ops", ops.load(config / "ops-eval.yaml"),
                 lambda case: ops.run_case(case, "local", backend, limits, budget, prompts), code_adds=True)]
    by_agent: dict[str, list] = {}
    for case in readers.load(config / "readers-eval.yaml"):
        by_agent.setdefault(case.agent, []).append(case)
    asked = analyse_job.load_prompts(prompts / "roadmap")
    found.append(Job("analyse", analyse.load(config / "analyse-eval.yaml"),
                     lambda case: analyse.run_case(case, backend, asked), code_adds=True))
    if roadmap:  # the same ideas against the whole of today's roadmap, which is what the button sends (B269)
        found.append(Job("analyse-full", analyse.load(config / "analyse-eval.yaml", roadmap),
                         lambda case: analyse.run_case(case, backend, asked), code_adds=True))
    return found + [Job(agent, cases, lambda case: readers.run_case(case, backend, made))
                    for agent, cases in by_agent.items()]


def sit(job: Job, rounds: int, said: Callable[[str], None]) -> Score:
    alone, harness, wrong, second = [], [], {}, {}
    for number in range(1, rounds + 1):
        results = []
        for case in job.cases:
            results.append(job.run(case))
        # A job with nothing for code to add is marked once, so the two scores are the same.
        after = [r.harness if job.code_adds else r.failed for r in results]
        alone.append(sum(not r.failed for r in results))
        harness.append(sum(not failed for failed in after))
        for result, failed in zip(results, after, strict=True):
            if result.second:
                second[result.id] = (second.get(result.id, (0, ""))[0] + 1, result.second)
            if failed:
                wrong[result.id] = (wrong.get(result.id, (0, ""))[0] + 1, "; ".join(failed))
        said(f"  {job.name} round {number}: {harness[-1]} of {len(results)}")
    return Score(job.name, len(job.cases), tuple(alone), tuple(harness),
                 tuple((case, times, why) for case, (times, why) in wrong.items()),
                 tuple((case, times, which) for case, (times, which) in second.items()))


def report(model: str, scores: Sequence[Score], rounds: int) -> str:
    lines = [f"Harness test of {model}, {rounds} rounds"]
    for s in scores:
        lines.append(f"{'PASS' if s.passes else 'not yet'}  {s.name}: {', '.join(map(str, s.harness))} of {s.total} "
                     f"(needs {s.needed} every round; model alone {', '.join(map(str, s.alone))})")
        lines += [f"    {case} wrong {times} of {rounds}: {why}" for case, times, why in s.wrong]
        lines += [f"    {case} passed {times} of {rounds} only by the second accepted answer, {which}"
                  for case, times, which in s.second]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="every job's cases, several times over, against one bar")
    parser.add_argument("--config", type=Path, default=Path("config"))
    parser.add_argument("--prompts", type=Path, default=Path("prompts"))
    parser.add_argument("--roadmap", type=Path, default=Path("roadmap/items.yaml"))
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--job", action="append", help="only this job; may be given more than once")
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error("at least one round")
    try:
        backend = LocalModel(args.base_url, timeout=900)
        chosen = [j for j in jobs(args.config, args.prompts, backend, args.roadmap) if not args.job or j.name in args.job]
        if not chosen:
            parser.error("no job of that name")
        model = backend.weights()
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} started; this takes a while", flush=True)
        scores = [sit(job, args.rounds, lambda line: print(line, flush=True)) for job in chosen]
    except (ops.CaseError, ModelGone, OSError, KeyError, ValueError) as exc:
        print(f"FAIL  not scored: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("\n" + report(model, scores, args.rounds))
    return 0


if __name__ == "__main__":
    sys.exit(main())
