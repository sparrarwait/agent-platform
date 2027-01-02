"""Test the agents that read the web on frozen texts, and mark their answers in code (decision B217).

    python -m agent_platform.evals.readers --cases C --config D --prompts P --journal J --textfile-dir T
    python -m agent_platform.evals.readers --cases C --config D --prompts P            # look, record nothing

The same idea as ops.py (B170 to B172): each agent's own code reads the text in a case, with only the
model real, and code marks what comes out. The news agent's `pick` is the job it gives Claude today, so
its cases show how near the Mac's model is to taking it over (B215). Nothing here reaches the internet.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from agent_platform import context
from agent_platform.agents.crazy_dave import ideas
from agent_platform.agents.crazy_dave import jobs as dave
from agent_platform.agents.crazy_dave.sources import Post
from agent_platform.agents.model import Block, ModelRefused
from agent_platform.agents.news import jobs as news
from agent_platform.agents.news.sources import Event, Item
from agent_platform.evals import ops
from agent_platform.evals.replay import Backend, LocalModel, ModelGone, Replay
from agent_platform.host import runs, textfile
from agent_platform.journal import Journal, JournalError

NOW = datetime(2026, 12, 20, 7, tzinfo=UTC)  # a Sunday: every case is in the week before it
JOBS = {"crazy-dave": {"idea"}, "news": {"summary", "story", "why", "pick"}}
_WORDS = {"names", "never"}
_EXPECT = {"idea": {"idea", "testable"}, "pick": {"read", "never", "repeats", "world"},
           "summary": _WORDS, "story": _WORDS, "why": _WORDS}
_KEYS = {"id", "agent", "job", "given", "expect", "answers"}


@dataclass(frozen=True)
class Case:
    id: str
    agent: str
    job: str
    given: dict[str, Any]
    expect: dict[str, Any]
    answers: dict[str, Any]
    sha256: str  # of what the model or the marking sees


@dataclass(frozen=True)
class Setup:
    """What the agents are given on the Mac."""

    limits: context.Limits
    prompts: Path
    news: news.Config
    dave: dave.Config


def setup(config: Path, prompts: Path) -> Setup:
    return Setup(context.load(config / "context.yaml"), prompts, news.load_config(config / "news.yaml"),
                 dave.load_config(config / "crazy-dave.yaml"))


def load(path: Path) -> list[Case]:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", "cases"} or data["version"] != 1 or not data["cases"]:
        raise ops.CaseError("the case file needs version 1 and cases")
    cases = []
    for raw in data["cases"]:
        if not isinstance(raw, dict) or set(raw) != _KEYS or raw["job"] not in JOBS.get(raw["agent"], ()):
            raise ops.CaseError(f"a case needs {sorted(_KEYS)}, with a job its agent has: {str(raw)[:80]}")
        if not raw["expect"] or not set(raw["expect"]) <= _EXPECT[raw["job"]]:
            raise ops.CaseError(f"{raw['id']}: expect may only have {sorted(_EXPECT[raw['job']])}")
        if set(raw["answers"]) != {"good", "bad"} or not raw["answers"]["bad"]:
            raise ops.CaseError(f"{raw['id']}: needs a good answer and at least one bad one, to test the marking")
        seen = {k: v for k, v in raw.items() if k != "answers"}
        cases.append(Case(**raw, sha256=hashlib.sha256(json.dumps(seen, sort_keys=True, default=str).encode()).hexdigest()))
    if len({c.id for c in cases}) != len(cases):
        raise ops.CaseError("two cases have the same id")
    return cases


def _events(raw: list[dict[str, Any]]) -> dict[str, Event]:
    return {f"E{n}": Event(e["day"], e["topic"], e["text"], (("https://example.org/", e.get("outlet", "Example News")),))
            for n, e in enumerate(raw, 1)}


def _words(case: Case, said: str) -> list[str]:
    if not said:
        return ["no usable answer, or a number or link that isn't in the text"]
    low = said.lower().replace("\u2019", "'")
    return [*(f"doesn't mention {' or '.join(w)}" for w in case.expect.get("names", []) if not any(x.lower() in low for x in w)),
            *(f"says \"{w}\"" for w in case.expect.get("never", []) if w.lower() in low)]


def _picked(case: Case, picks: Any) -> list[str]:
    stories = [key for keys in picks.world for key in keys]
    chosen = {*picks.read, *picks.listen, *picks.aware, *stories}
    want = case.expect
    wrong = [f"didn't choose {k} to read" for k in want.get("read", []) if k not in picks.read]
    wrong += [f"left out the story {k}" for k in want.get("world", []) if k not in stories]
    wrong += [f"chose {k}" for k in want.get("never", []) if k in chosen]
    if len(set(want.get("repeats", [])) & set(picks.read)) > 1:
        wrong.append(f"chose more than one of {', '.join(want['repeats'])}, which say the same")
    return wrong


def _news(case: Case, world: Replay, made: Setup) -> list[str]:
    given = case.given
    agent = news.News(world, lambda url: "", made.news, made.limits, 0, made.prompts, Path("none"),  # type: ignore[arg-type]
                      clock=lambda: NOW, log=lambda _: None, chooser="local")
    if case.job == "pick":
        # What the local model's summaries would have said is part of the case, so only the choice is tested.
        items = {f"A{n}": Item("article", "Example", i["title"], f"https://example.org/{n}", NOW, i["minutes"], "", i["about"])
                 for n, i in enumerate(given["items"], 1)}
        events = _events(given["events"])
        shown = {k: agent.describe(i, NOW) for k, i in items.items()} | {k: news.event_line(k, e) for k, e in events.items()}
        try:
            return _picked(case, agent.ask_chooser(items, events, shown, NOW))
        except ModelRefused as exc:
            return [f"no usable answer: {exc}"]
    if case.job == "story":
        text = "\n".join(news.event_line(k, e) for k, e in _events(given["events"]).items())
        return _words(case, agent.tell(text, NOW))
    if case.job == "why":
        return _words(case, agent.say_why(Block("The choice", NOW, f"{given['title']}\n{given['text']}"), NOW))
    item = Item("article", "Example", given["title"], "https://example.org/", NOW, 5, given["text"])
    agent.describe(item, NOW)
    return _words(case, agent.summaries[item.url])


def _dave(case: Case, world: Replay, made: Setup) -> list[str]:
    agent = dave.Dave(world, lambda url: "", made.dave, made.limits, made.prompts, clock=lambda: NOW,  # type: ignore[arg-type]
                      log=lambda _: None, sleep=lambda _: None)
    found = agent.examine(Post("Example", case.given["title"], "https://example.org/", NOW, case.given["text"]), NOW)
    if isinstance(found, ideas.Idea):
        if not case.expect["idea"]:
            return ["found an idea where there is none to keep"]
        return [] if found.testable == case.expect["testable"] else ["wrong about whether we have the prices to test it"]
    if case.expect["idea"]:
        return [f"missed the idea: {found or 'said there was none'}"]
    # Code throws out an idea about one company, or without the post's own words for it (B204). Then nothing was kept.
    return [] if found in ("", "about one company", ideas.NOT_QUOTED) else [f"an answer that failed the checks: {found}"]


def run_case(case: Case, backend: Backend, made: Setup, clock: Callable[[], float] = time.monotonic) -> ops.Result:
    start = clock()
    world = Replay("local", backend, NOW)
    try:
        failed = (_dave if case.agent == "crazy-dave" else _news)(case, world, made)
        calls = world.recorded(f"{case.agent.replace('-', '_')}.local_call") + world.recorded("news.model_call")
        if any(c["budget_fill"] > ops.MOST_FILL for c in calls):
            failed.append(f"the prompt filled over {ops.MOST_FILL:.0%} of its budget")
    except ModelGone:
        raise
    except Exception as exc:  # noqa: BLE001 - an agent that crashes fails the case, not the run
        failed = [f"crashed: {type(exc).__name__}: {exc}"]
    # The agent's own code has already read the answer, so what is wrong here is wrong with the harness too.
    return ops.Result(case.id, case.sha256, tuple(failed), (world.answers or [""])[-1][:ops.MOST_ANSWER],
                      round(clock() - start, 1), harness=tuple(failed))


def without_a_model(case: Case) -> ops.Result:
    """The same case with no AI, for the harness to compare with (B274): where words are wanted, the text's
    own first two sentences. Code has no way to say whether a post holds an idea, or to choose what to read."""
    given = case.given
    text = " ".join(e["text"] for e in given["events"]) if case.job == "story" else given.get("text", "")
    said = " ".join(re.split(r"(?<=[.!?])\s+", " ".join(text.split()))[:2])
    if case.job in ("idea", "pick"):
        failed = ["no usable answer: nothing does this without a model"]
    else:
        failed = _words(case, said)
    return ops.Result(case.id, case.sha256, tuple(failed), said[:ops.MOST_ANSWER], 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.evals.readers", description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True, help="the agents' config directory")
    parser.add_argument("--prompts", type=Path, required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--journal", type=Path, help="record the run here")
    parser.add_argument("--textfile-dir", type=Path, help="leave the scores here for Prometheus")
    parser.add_argument("--tag", default="", help="a setting that differs from how the model runs (B219)")
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    at = now.isoformat(timespec="seconds")
    try:
        cases, made, backend = load(args.cases), setup(args.config, args.prompts), LocalModel(args.base_url, tag=args.tag)
        weights = backend.weights()
        results: dict[str, list[ops.Result]] = {}
        for case in cases:
            result = run_case(case, backend, made)
            results.setdefault(case.agent, []).append(result)
            # "wrong", not "fail", for the reason in ops.py.
            why = "" if args.journal or not result.failed else ": " + "; ".join(result.failed)
            print(f"{at} {'wrong' if result.failed else 'right'} {case.id} ({result.seconds:.0f}s){why}", flush=True)
        if args.journal:
            with Journal(args.journal) as journal:
                earlier = [e.payload for e in journal.events(kind=ops.KIND) if e.actor == ops.ACTOR]
                for agent, scored in results.items():
                    slips = ops.slipped(scored, "local", earlier, agent, weights)
                    event = ops.payload(scored, "local", weights, args.prompts, slips, agent,
                                        ops.stuck(scored, "local", earlier, agent, weights))
                    journal.append(ops.ACTOR, ops.KIND, event)
                    if args.textfile_dir:
                        textfile.write(args.textfile_dir, f"agent_eval_{agent.replace('-', '_')}.prom", ops.gauges(event, now))
    except (ops.CaseError, ModelGone, JournalError, OSError, KeyError, ValueError) as exc:
        print(f"{at} FAIL  not scored: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"{at} PASS  scored " + ", ".join(f"{a} {sum(not r.failed for r in rs)} of {len(rs)}" for a, rs in results.items()))
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("eval-readers", main))
