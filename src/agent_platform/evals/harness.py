"""The one harness: every job's cases, marked by code, three ways side by side (decisions B267 and B274).

    ./scripts/harness.sh                          on the Mac's model, three rounds
    ./scripts/harness.sh --ask                    also write down what Claude hasn't been asked yet

A job brings its cases, the steps that answer one and how an answer is marked, and it states its loop
(B277): what starts it, how the work is checked, the most tries it gets and when it hands over to the owner.
The report prints these. They are statements: the limits on a live agent are its own. Each case is then answered with no AI, by the Mac's model, and by Claude. The
steps and the marking are the same for both models. A job that only needs one question for each case is a
file in `config/evals/`, so a new one takes cases and no code:

    version: 1
    system: The instructions.
    loop:
      trigger: What starts the job.
      check: How its work is checked.
      tries: 1
      hands_over: When it goes to the owner, and what happens meanwhile.
    cases:
      - {id: a-case, prompt: The question., check: equals, expected: yes}

`check` is one of those in agent_platform.models.compare.

Cases made from the owner's own words are never in this repository. They are read from a folder on the Mac
(`--private`, ~/platform-study/cases), where Claude's marks of written answers are kept too: see
agent_platform.evals.private.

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
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from agent_platform import context
from agent_platform.agents import reading
from agent_platform.agents.model import ModelRefused
from agent_platform.agents.model_scout import research
from agent_platform.agents.ops.jobs import ALL_NORMAL
from agent_platform.evals import ops, private, readers
from agent_platform.evals.replay import Backend, LocalModel, ModelGone, Replay
from agent_platform.identity import registry
from agent_platform.models import compare
from agent_platform.pages import explainers, feedback
from agent_platform.pages.analyse import Unusable

ROUNDS = 3
CLAUDE = Path("config/claude-answers.jsonl")  # this checkout's, which harness.sh starts in
ASK = Path("platform-study/claude-questions.jsonl")  # in the home folder
PRIVATE = Path("platform-study/cases")  # in the home folder
NO_ANSWER = private.NO_ANSWER  # how a marker says the model gave nothing code could use
BAR = 7 / 8  # of a job's cases, with the harness, in every round: 14 of the ops agent's 16


@dataclass(frozen=True)
class Loop:
    """What starts a job, how its work is checked, when it stops and when a person takes over (B277)."""

    trigger: str
    check: str
    tries: int  # the most for one piece of work
    hands_over: str

    def __post_init__(self) -> None:
        if not all(isinstance(v, str) and v.strip() for v in (self.trigger, self.check, self.hands_over)) \
                or type(self.tries) is not int or self.tries < 1:
            raise ops.CaseError("a job states its trigger, its check, at least one try and when it hands over")


@dataclass(frozen=True)
class Job:
    """What a job brings to the harness."""

    name: str
    cases: Sequence
    run: Callable[[Any, Backend], ops.Result]  # the job's steps on one case with this model, and the marking
    loop: Loop
    code: Callable[[Any], ops.Result] | None = None  # the same case and marking with no AI
    code_adds: bool = False  # whether its results say what code did with the answer
    hidden: frozenset[str] = frozenset()  # cases the report counts and never names
    only_when_named: bool = False  # a long job, left out unless --job asks for it
    apart: Callable[[Sequence[ops.Result]], str] | None = None  # counts the total hides, reported beside it


@dataclass(frozen=True)
class Tally:
    """One way of answering, over every case once."""

    right: int = 0
    wrong: int = 0
    unsure: int = 0
    not_asked: int = 0
    unmarked: int = 0  # written answers Claude has not marked yet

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
    loop: Loop | None = None
    hidden: frozenset[str] = frozenset()
    held: Tally = Tally()  # the Mac's model on the hidden cases, every round
    apart: str = ""  # what the job counts beside the total: the Mac's model, every round
    code_apart: str = ""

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


def _answer(case: compare.Case, said: str, suite: compare.Suite, seconds: float,
            mark: Callable[[compare.Case, str], bool] = compare.score) -> ops.Result:
    if not compare.clean(said):
        failed: tuple[str, ...] = (NO_ANSWER,)
    else:
        failed = () if mark(case, said) else (f"said {compare.clean(said)[:80]!r}",)
    sha = hashlib.sha256(json.dumps([suite.system, case.prompt, case.check, case.expected], sort_keys=True).encode()).hexdigest()
    return ops.Result(case.id, sha, failed, said[:ops.MOST_ANSWER], seconds)


def file_job(name: str, path: Path, loop: Loop | None = None,
             mark: Callable[[compare.Case, str], bool] = compare.score) -> Job:
    """A job from a file of cases. With no AI, the commonest right answer is given to every case."""
    data = yaml.safe_load(path.read_text())
    if loop is None:
        stated = data.pop("loop", None) if isinstance(data, dict) else None
        if not isinstance(stated, dict) or set(stated) != {"trigger", "check", "tries", "hands_over"}:
            raise ops.CaseError(f"{path.name} needs a loop with a trigger, a check, tries and hands_over")
        loop = Loop(**stated)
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
        return _answer(case, said, suite, round(time.monotonic() - start, 1), mark)

    labels = Counter(c.expected for c in suite.cases if c.check == "equals")
    common = labels.most_common(1)[0][0] if labels else ""

    def code(case: compare.Case) -> ops.Result:
        return _answer(case, common if case.check == "equals" else "", suite, 0, mark)

    return Job(name, suite.cases, run, loop, code if labels else None)


# --- the jobs ----------------------------------------------------------------------------------------


def jobs(config: Path, prompts: Path, plain: bool = False) -> list[Job]:
    """Every job: the agents', which run their own code on a case, then each file of cases. `plain` lets no agent's
    model reason first, whatever its limits say."""
    limits = context.load(config / "context.yaml")
    if plain:
        limits = replace(limits, agents={name: replace(a, thinking_tokens=0) for name, a in limits.agents.items()})
    budget = registry.load(config / "agents.yaml").agents["ops"].claude_budget_usd_month
    made = readers.setup(config, prompts)

    def ops_case(case: ops.Case, backend: Backend) -> ops.Result:
        return ops.run_case(case, "local", backend, limits, budget, prompts)

    found = [Job("ops", ops.load(config / "ops-eval.yaml"), ops_case,
                 Loop("an urgent alert, the daily digest or the weekly drift check",
                      "code marks the kill switch answer, the cause named and every number", limits.agents["ops"].max_turns,
                      "the facts reach you without the model's words, and urgent alerts reach Telegram anyway"),
                 lambda case: ops_case(case, Silent()), code_adds=True)]
    by_agent: dict[str, list] = {}
    for case in readers.load(config / "readers-eval.yaml"):
        by_agent.setdefault(case.agent, []).append(case)
    loops = {
        "news": Loop("Sunday 07:00, for the weekly digest", "code refuses a number or link that isn't in the text", 1,
                     "never during a run: the item is left out, and you read the digest"),
        "crazy-dave": Loop("Saturday 08:00, each week", "code wants the post's own words for an idea and throws out one about a single company", 1,
                           "never during a run: the post is left out, and you read the list"),
    }
    found += [Job(agent, cases, lambda case, backend: readers.run_case(case, backend, made), loops[agent],
                  readers.without_a_model) for agent, cases in by_agent.items()]
    files = {"short-questions": config / "model-eval.yaml",
             **{p.stem: p for p in sorted((config / "evals").glob("*.yaml"))}}
    if taken := {j.name for j in found} & set(files):
        raise ops.CaseError(f"a file of cases has the name of a job: {', '.join(sorted(taken))}")
    # The short questions' file is also read by the model comparison, which takes no other keys.
    short = Loop("a harness run or a model trial", "code compares each answer with the expected one", 1,
                 "never: it is only a test, and its score is for you to read")
    makers = {"learning-comments": comment_job, "explainer-marks": lambda path: explainer_job(path, prompts),
              "model-research": lambda path: research_job(path, limits, prompts)}
    made_of_files = [makers[name](path) if name in makers
                     else file_job(name, path, short if name == "short-questions" else None)
                     for name, path in files.items()]
    return found + made_of_files


@dataclass(frozen=True)
class ExplainerCase:
    id: str
    topic: str
    words: str
    point: str
    says: str
    right: str  # covered or missed


def offered(case: compare.Case) -> tuple[list[dict[str, str]], str]:
    """The ideas listed in a comment case, and the comment."""
    listed, _, words = case.prompt.partition("\n\nThe comment:\n")
    return ([{"id": i, "name": n, "what": ""} for i, n in re.findall(r"^- (idea-[\w-]+): (.*)$", listed, re.MULTILINE)],
            words)


def kept_by_the_agent(case: compare.Case, said: str) -> bool:
    """A comment is marked by the agent's own reader (B328): the answer has to be one it can use, and the
    idea the case is about has to be among those it keeps."""
    try:
        related, _, _ = feedback.read(compare.clean(said), {i["id"] for i in offered(case)[0]})
    except Unusable:
        return False
    return case.expected in related


def comment_job(path: Path) -> Job:
    """The comment cases, with a plain look-up for no AI: the listed idea sharing the most words."""
    job = file_job("learning-comments", path, mark=kept_by_the_agent)
    suite = compare.Suite(1, "by words", tuple(job.cases), "")

    def code(case: compare.Case) -> ops.Result:
        ideas, words = offered(case)
        said = json.dumps({"related": [i["id"] for i in feedback.closest(words, ideas, 1)], "missed": [], "change": "-"})
        return _answer(case, said, suite, 0, kept_by_the_agent)

    return replace(job, code=code)


FALSE_TICK = "ticked a point that isn't there"


def explainer_job(path: Path, prompts: Path) -> Job:
    """Made-up explanations with the right mark for each point, asked and read by the analyst's own code.

    For a point that isn't there, "not sure" is as good as "missed": neither ticks it off. Ticking it off is
    the mistake that matters, so those are counted beside the total. With no AI, a point counts as covered
    when the explanation shares half of its longer words."""
    data = yaml.safe_load(path.read_text())
    if set(data) != {"version", "loop", "explanations"}:
        raise ops.CaseError(f"{path.name} needs exactly a version, a loop and explanations")
    system = (prompts / "roadmap" / f"{explainers.QUESTION}.md").read_text()
    topics = {t["id"]: t for t in (yaml.safe_load(f.read_text()) for f in (path.parents[2] / "learn/explainers").glob("*.yaml"))}
    cases = []
    for one in data["explanations"]:
        topic = topics[one["topic"]]
        says = {p["id"]: p["says"] for p in topic["points"]}
        cases += [ExplainerCase(f"{one['id']}-{point}", topic["name"], one["words"], point, says[point], mark)
                  for mark in (explainers.COVERED, explainers.MISSED) for point in one.get(mark, [])]

    def marked(case: ExplainerCase, mark: str, said: str, seconds: float) -> ops.Result:
        ticked, there = mark == explainers.COVERED, case.right == explainers.COVERED
        failed = () if ticked == there else (FALSE_TICK,) if ticked else (f"marked a covered point as {mark}",)
        sha = hashlib.sha256(json.dumps([system, case.topic, case.words, case.says, case.right]).encode()).hexdigest()
        return ops.Result(case.id, sha, failed, said[:ops.MOST_ANSWER], seconds)

    def run(case: ExplainerCase, backend: Backend) -> ops.Result:
        start, said = time.monotonic(), []
        [got] = explainers.mark(backend.chat, system, case.topic, case.words, [{"id": case.point, "what": case.says}], said.append)
        return marked(case, got["mark"], said[-1] if said else "", round(time.monotonic() - start, 1))

    def code(case: ExplainerCase) -> ops.Result:
        point, held = (set(re.findall(r"\b[a-z]{5}", text.lower())) for text in (case.says, case.words))
        return marked(case, explainers.COVERED if 2 * len(point & held) >= len(point) else explainers.MISSED, "", 0)

    def apart(results: Sequence[ops.Result]) -> str:
        return f"{sum(FALSE_TICK in r.failed for r in results)} times in {len(results)} it {FALSE_TICK}"

    return Job("explainer-marks", cases, run, Loop(**data["loop"]), code, apart=apart)


@dataclass(frozen=True)
class ReadingCase:
    id: str
    question: str
    source: research.Source
    expect: dict[str, Any]
    good: str
    bad: str


FALSE_RESULT = "took a claim for a test result"


def research_job(path: Path, limits: context.Limits, prompts: Path) -> Job:
    """The model scout's reading, by its own code: for a subject (B424). Taking a claim for a result is the mistake that matters, so it is counted beside the total. With no AI, a text with a percentage or a table shows a result."""
    data = yaml.safe_load(path.read_text())
    if set(data) != {"version", "loop", "question", "cases"}:
        raise ops.CaseError(f"{path.name} needs exactly a version, a loop, a question and cases")
    cases = [ReadingCase(c["id"], data["question"], research.Source("Paper", c["title"], "https://example.org/", readers.NOW, c["text"].strip()),
                         c["expect"], c["good"], c["bad"]) for c in data["cases"]]
    system = (prompts / "model-scout" / "read.md").read_text()

    def marked(case: ReadingCase, note: research.Note | None, said: str, seconds: float) -> ops.Result:
        got, words = (note.evidence, f"{note.claim} {note.catch}".lower()) if note else (research.NOTHING, "")
        failed = []
        if got != case.expect["evidence"]:
            failed.append(FALSE_RESULT if got == research.MEASURED else f"said {got}, and it is {case.expect['evidence']}")
        failed += [f"doesn't mention {' or '.join(w)}" for w in case.expect.get("names", []) if not any(x.lower() in words for x in w)]
        failed += [f"says {w!r}" for w in case.expect.get("never", []) if w.lower() in words]
        sha = hashlib.sha256(json.dumps([system, case.question, case.source.title, case.source.text, case.expect]).encode()).hexdigest()
        return ops.Result(case.id, sha, tuple(failed), said[:ops.MOST_ANSWER], seconds)

    def run(case: ReadingCase, backend: Backend) -> ops.Result:
        start, world = time.monotonic(), Replay("local", backend, readers.NOW)

        def ask(task: str, blocks: list, question: str, now: datetime) -> str:
            return reading.ask_local("model-scout", world, limits, prompts, task, blocks, question, now)  # type: ignore[arg-type]

        try:
            note = research.take_note(ask, case.question, case.source, readers.NOW)
            result = marked(case, note, (world.answers or [""])[-1], 0)
        except (ModelRefused, research.Rejected) as exc:
            result = replace(marked(case, None, (world.answers or [""])[-1], 0), failed=(f"{NO_ANSWER}: {exc}",))
        result = replace(result, answer=" ".join(world.answers)[:ops.MOST_ANSWER])
        return replace(result, seconds=round(time.monotonic() - start, 1))

    def code(case: ReadingCase) -> ops.Result:
        text = case.source.text
        shown = "%" in text or text.count("|") > 6
        claim, evidence = text.split(".")[0], research.MEASURED if shown else research.CLAIMED
        return marked(case, research.Note(case.source, claim, evidence, "", ""), "", 0)

    def apart(results: Sequence[ops.Result]) -> str:
        return f"{sum(FALSE_RESULT in r.failed for r in results)} times in {len(results)} it {FALSE_RESULT}"

    return Job(path.stem, cases, run, Loop(**data["loop"]), code, apart=apart)


def private_job(found: private.Found) -> Job:
    return Job(found.name, found.cases, found.run, Loop(**found.loop), found.code,
               hidden=frozenset(c.id for c in found.cases if c.hidden), apart=found.apart)


# --- sitting it --------------------------------------------------------------------------------------


def after(job: Job, result: ops.Result) -> tuple[str, ...]:
    """What is wrong once code has had its say. A job with nothing for code to add is marked once."""
    return result.harness if job.code_adds else result.failed


def mark_of(failed: tuple[str, ...]) -> str:
    """Which of a tally's counts an answer goes in."""
    if not failed:
        return "right"
    if failed[0] == private.NOT_MARKED:
        return "unmarked"
    return "unsure" if failed[0].startswith(NO_ANSWER) else "wrong"


def tally(job: Job, run: Callable[[Any], ops.Result]) -> Tally:
    counts: Counter[str] = Counter()
    for case in job.cases:
        try:
            failed = after(job, run(case))
        except NotAsked:
            counts["not_asked"] += 1
            continue
        counts[mark_of(failed)] += 1
    return Tally(**counts)


def sit(job: Job, backend: Backend, rounds: int, claude: Claude, said: Callable[[str], None]) -> Score:
    alone, harness, wrong, second, counts, held = [], [], {}, {}, Counter(), Counter()
    every = []
    for number in range(1, rounds + 1):
        results = []
        for case in job.cases:
            results.append(job.run(case, backend))
            if len(results) % 25 == 0:
                said(f"    {len(results)} of {len(job.cases)}")
        every += results
        alone.append(sum(not r.failed for r in results))
        harness.append(sum(not after(job, r) for r in results))
        for result in results:
            failed = after(job, result)
            counts[mark_of(failed)] += 1
            if result.id in job.hidden:
                held[mark_of(failed)] += 1
            if result.second:
                second[result.id] = (second.get(result.id, (0, ""))[0] + 1, result.second)
            if failed and mark_of(failed) != "unmarked":
                wrong[result.id] = (wrong.get(result.id, (0, ""))[0] + 1, "; ".join(failed))
        said(f"  {job.name} round {number}: {harness[-1]} of {len(results)}")
    return Score(job.name, len(job.cases), tuple(alone), tuple(harness),
                 tuple((case, times, why) for case, (times, why) in wrong.items()),
                 tuple((case, times, which) for case, (times, which) in second.items()),
                 Tally(**counts), tally(job, job.code) if job.code else None,
                 tally(job, lambda case: job.run(case, claude)), job.loop, job.hidden, Tally(**held),
                 job.apart(every) if job.apart else "",
                 job.apart([job.code(c) for c in job.cases]) if job.apart and job.code else "")


def _right(t: Tally | None, total: int) -> str:
    if t is None:
        return "no way"
    if t.not_asked == total:
        return "not asked"
    waiting = [f"{n} {what}" for n, what in ((t.not_asked, "not asked"), (t.unmarked, "to mark")) if n]
    return f"{t.right} of {total}" + (f" ({', '.join(waiting)})" if waiting else "")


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
        if s.apart:
            lines.append(f"    Mac's model: {s.apart}")
        if s.code_apart:
            lines.append(f"    no AI: {s.code_apart}")
        lines += [f"    {case} wrong {times} of {rounds}: {why}" for case, times, why in s.wrong if case not in s.hidden]
        lines += [f"    {case} passed {times} of {rounds} only by the second accepted answer, {which}"
                  for case, times, which in s.second]
        if s.hidden:
            lines.append(f"    hidden cases, never named: right {_sure(s.held)}")
        if s.local.unmarked:
            lines.append(f"    {s.local.unmarked} answers waiting for Claude's mark, counted as not right until then")
        if s.local.unsure:
            lines.append(f"    unsure {s.local.unsure} times")
        if s.loop:
            lines += [f"    starts: {s.loop.trigger}", f"    checked: {s.loop.check}", f"    most tries: {s.loop.tries}",
                      f"    hands over: {s.loop.hands_over}"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="every job's cases, with no AI, the Mac's model and Claude")
    parser.add_argument("--config", type=Path, default=Path("config"))
    parser.add_argument("--prompts", type=Path, default=Path("prompts"))
    parser.add_argument("--private", type=Path, default=Path.home() / PRIVATE, help="the folder of the owner's own cases")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--job", action="append", help="only this job; may be given more than once")
    parser.add_argument("--plain", action="store_true", help="no reasoning first, whatever the agents' limits say (B426)")
    parser.add_argument("--ask", action="store_true", help=f"write the questions Claude has no reply for to ~/{ASK}")
    parser.add_argument("--check", action="store_true", help="only see that every case can be read, and ask no model")
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error("at least one round")
    try:
        backend = LocalModel(args.base_url, timeout=900)
        own, marks = private.load(args.private, args.prompts)
        from agent_platform.evals import one_part  # it builds a `Job`, so it can't be imported above

        every = jobs(args.config, args.prompts, args.plain) + [private_job(found) for found in own]
        every += [one_part.job(args.config.resolve().parent, args.prompts, marks, d) for d in ("gateway", "local-model")]
        if len({j.name for j in every}) != len(every):
            raise ops.CaseError("a private job has the name of another job")
        chosen = [j for j in every if (j.name in args.job if args.job else not j.only_when_named)]
        if not chosen:
            parser.error("no job of that name")
        if args.check:
            print(f"{len(chosen)} jobs can be read")
            return 0
        claude = Claude(CLAUDE)
        claude.replies.update(Claude(args.private / private.REPLIES).replies)
        model = backend.weights()
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} started; this takes a while", flush=True)
        scores, to_mark = [], None
        for job in chosen:
            scores.append(sit(job, backend, args.rounds, claude, lambda line: print(line, flush=True)))
            if marks.pending:
                to_mark = marks.write()  # after each job, so that a run that stops keeps them
        if args.ask:
            asked = Path.home() / ASK
            asked.parent.mkdir(parents=True, exist_ok=True)
            asked.write_text("".join(json.dumps(q, ensure_ascii=False) + "\n" for q in claude.asked.values()))
    except (ops.CaseError, compare.SuiteError, ModelGone, OSError, KeyError, ValueError) as exc:
        print(f"FAIL  not scored: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("\n" + report(model, scores, args.rounds))
    if to_mark:
        print(f"\n{len(marks.pending)} written answers for Claude to mark: {to_mark}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
