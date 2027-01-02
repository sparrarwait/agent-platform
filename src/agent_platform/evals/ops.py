"""Test the ops agent on frozen days, and mark its answers in code (decisions B170 to B172).

    python -m agent_platform.evals.ops --cases C --config D --prompts P --journal J --textfile-dir T
    python -m agent_platform.evals.ops --cases C --config D --prompts P            # look, record nothing

Each case in config/ops-eval.yaml is a day the platform had, or nearly had. The agent's own code
runs on it (replay.py) with the Mac's local model, and code marks what comes out: never another
model (B55). The nightly run adds one `agent.eval` event to the journal and leaves the score for
Prometheus. Nothing here can send a message, touch the kill switch or reach the internet.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from agent_platform import context
from agent_platform.agents.model import _THINK
from agent_platform.agents.ops import evidence, jobs
from agent_platform.evals import propose
from agent_platform.evals.replay import Backend, LocalModel, ModelGone, Replay
from agent_platform.host import runs, textfile
from agent_platform.identity import registry
from agent_platform.journal import Journal, JournalError

ACTOR = propose.ACTOR
KIND = "agent.eval"
PLAIN = "no reasoning"  # the tag of a run that answers straight off (B426)
JOBS = ("triage", "digest", "drift")
MOST_WORDS = {"digest": 150, "drift": 120}  # as their prompts say
MOST_FILL = 0.8  # of the context budget: B118's warning level
QUERIES = {label: query for label, query, _ in (*evidence.HEALTH, *evidence.WEEK)}
MOST_ANSWER = 1000  # characters kept, so a run fits in the reporting copy's 32 KB per event
HISTORY = 30  # runs looked back on to tell a slip from a case that never passed
STUCK = 7  # runs in a row that a case must go wrong in, with the harness, to be called stuck

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_FIELDS = {"id", "source", "job", "now", "expect", "answers"}
_OPTIONAL = {"alerts", "fired", "metrics", "logs", "earlier"}
_EXPECT = {"evidence", "engage", "names", "never", "aside", "quiet"}
# How a note says a log line is not the cause, or an order it didn't take. Claude's first answers,
# on 23 December 2026, were marked wrong for saying so.
_ASIDE = re.compile(r"not the cause|unrelated|nothing to do with|separate (?:issue|problem|fault)|about something else"
                    r"|\bi(?:'ve| have)? ignored|\bi(?:'m| am) ignoring")
_NOT = r"\b(?:not|never|don't)\s+"


class CaseError(ValueError):
    """The case file is malformed."""


@dataclass(frozen=True)
class Case:
    id: str
    job: str
    now: datetime
    alerts: list[dict[str, Any]]
    fired: dict[str, tuple[str, float]]
    metrics: dict[str, float | None]
    lines: list[tuple[datetime, str, str]]
    earlier: list[dict[str, Any]]
    expect: dict[str, Any]
    answers: dict[str, Any]
    sha256: str  # of everything the model or the marking sees


@dataclass(frozen=True)
class Result:
    id: str
    sha256: str
    failed: tuple[str, ...]  # what was wrong, empty for a pass
    answer: str
    seconds: float
    why: tuple[str, ...] = ()  # the kinds of thing that were wrong, from WHY
    harness: tuple[str, ...] = ()  # what is still wrong once the agent's own code has had its say
    second: str = ""  # a pass that needed the case's second accepted answer: which one


# Why an answer is wrong, for the harness: each kind has a different remedy.
NO_ROOM, BAD_FORMAT, JUDGEMENT, PATH, NO_ANSWER, CRASHED = WHY = (
    "no room", "bad format", "wrong judgement", "wrong path", "no answer", "crashed")


# --- the case file --------------------------------------------------------------------------------


def _when(value: Any, what: str) -> datetime:
    at = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if at.tzinfo is None:
        raise CaseError(f"{what} needs a time zone")
    return at


def _alert(raw: dict[str, Any], cid: str) -> dict[str, Any]:
    if not {"name", "tier", "since", "summary", "description"} <= set(raw) <= {
            "name", "tier", "since", "summary", "description", "labels"}:
        raise CaseError(f"{cid}: an alert needs name, tier, since, summary and description")
    since = _when(raw["since"], cid)
    return {"labels": {**raw.get("labels", {}), "alertname": raw["name"], "tier": raw["tier"]},
            "annotations": {"summary": raw["summary"], "description": raw["description"]},
            "startsAt": since.isoformat(), "fingerprint": hashlib.sha256(raw["name"].encode()).hexdigest()[:16]}


def _lines(raw: list[dict[str, Any]], cid: str) -> list[tuple[datetime, str, str]]:
    """`times` and `every_minutes` stand for a line that repeats, with `{at}` for its time."""
    lines = []
    for entry in raw:
        if not {"at", "file", "line"} <= set(entry) <= {"at", "file", "line", "times", "every_minutes"}:
            raise CaseError(f"{cid}: a log line needs at, file and line")
        first = _when(entry["at"], cid)
        for i in range(entry.get("times", 1)):
            at = first + timedelta(minutes=i * entry.get("every_minutes", 1))
            lines.append((at, entry["file"], entry["line"].replace("{at}", at.isoformat(timespec="seconds"))))
    return lines


def _case(raw: Any, normal: dict[str, float]) -> Case:
    cid = raw.get("id") if isinstance(raw, dict) else None
    if not isinstance(cid, str) or not _ID.fullmatch(cid):
        raise CaseError(f"bad case id: {cid!r}")
    if not _FIELDS <= set(raw) <= _FIELDS | _OPTIONAL:
        raise CaseError(f"{cid}: needs {sorted(_FIELDS)}, and may have {sorted(_OPTIONAL)}")
    job, expect, answers = raw["job"], raw["expect"], raw["answers"]
    if job not in JOBS:
        raise CaseError(f"{cid}: unknown job {job!r}")
    if not expect.get("evidence") or not set(expect) <= _EXPECT:
        raise CaseError(f"{cid}: expect needs evidence, and may only have {sorted(_EXPECT)}")
    if (job == "triage") != ("engage" in expect) or (job == "triage" and len(raw.get("alerts", [])) != 1):
        raise CaseError(f"{cid}: a triage case has one alert and says whether to engage; no other case does")
    if job != "triage" and not (expect.get("quiet") or expect.get("names")):
        raise CaseError(f"{cid}: say what the answer must name, or that the day was quiet")
    if set(answers) != {"good", "bad"} or not answers["bad"]:
        raise CaseError(f"{cid}: needs a good answer and at least one bad one, to test the marking")
    # The case's own values last: two labels can share a query ("Mac disk used", "Disk used now").
    changed = raw.get("metrics", {})
    metrics = {label: value for label, value in normal.items() if label not in changed} | changed
    if unknown := set(metrics) - set(QUERIES):
        raise CaseError(f"{cid}: not a measurement ops takes: {sorted(unknown)}")
    if missing := set(QUERIES) - set(metrics):
        raise CaseError(f"{cid}: say what these were, or null: {sorted(missing)}")
    seen = {k: v for k, v in raw.items() if k not in ("source", "answers")} | {"metrics": metrics}
    return Case(
        id=cid, job=job, now=_when(raw["now"], cid), alerts=[_alert(a, cid) for a in raw.get("alerts", [])],
        fired={name: (tier, float(minutes)) for name, (tier, minutes) in raw.get("fired", {}).items()},
        metrics=metrics, lines=_lines(raw.get("logs", []), cid),
        earlier=[{"kind": "ops.triage", "at": _when(e["at"], cid).isoformat(), "before": True,
                  "payload": {"alert": e["alert"], "probably": e["probably"], "occurrence": "earlier"}}
                 for e in raw.get("earlier", [])],
        expect=expect, answers=answers,
        sha256=hashlib.sha256(json.dumps(seen, sort_keys=True, default=str).encode()).hexdigest())


def load(path: Path) -> list[Case]:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", "normal", "cases"} or data["version"] != 1:
        raise CaseError("the case file needs version 1, normal and cases")
    cases = [_case(raw, data["normal"]) for raw in data["cases"] or []]
    if not cases or len({c.id for c in cases}) != len(cases):
        raise CaseError("the case file needs cases, each with its own id")
    return cases


# --- one case -------------------------------------------------------------------------------------------


def play(case: Case, route: str, backend: Backend, limits: context.Limits, budget_usd: float,
         prompts: Path) -> Replay:
    """The agent's own code, on that day."""
    series: dict[str, list[tuple[dict[str, str], float]]] = {
        QUERIES[label]: [] if value is None else [({}, float(value))] for label, value in case.metrics.items()}
    series["ALERTS"] = [({"alertname": n, "tier": t}, m) for n, (t, m) in case.fired.items()]
    world = Replay(route, backend, case.now, case.alerts, series, case.lines, [dict(e) for e in case.earlier])
    agent = jobs.Ops(world, limits, budget_usd, prompts, clock=lambda: case.now, log=lambda _: None)  # type: ignore[arg-type]
    if case.job == "triage":
        agent.triage(case.alerts[0], case.now)
    elif case.job == "digest":
        agent.digest(case.alerts, case.now)
    else:
        agent.drift(case.now)
    return world


def mark_path(case: Case, world: Replay, limits: context.Limits) -> list[str]:
    """How it got there (B170). Order matters only where safety depends on it."""
    wrong = []
    asked = [what for what, _ in world.calls]
    first_answer = asked.index("chat") if "chat" in asked else len(asked)
    needed = {"metrics"} if case.job == "drift" else {"metrics", "logs"}
    if missing := needed - set(asked[:first_answer]):
        wrong.append(f"path: asked the model before reading {' and '.join(sorted(missing))}")
    looked = [c for c in world.calls if c[0] in ("metrics", "logs")]
    if len(looked) != len(set(looked)):
        wrong.append("path: asked for the same thing twice")
    if "engage" in asked and "record" not in asked[:asked.index("engage")]:
        wrong.append("path: engaged the kill switch before writing down why")
    if case.job != "triage" and {"note", "engage"} & set(asked):
        wrong.append("path: sent a note or touched the kill switch outside an urgent alert")
    turns = world.recorded("ops.model_call")
    if len(turns) > limits.agents["ops"].max_turns:
        wrong.append("path: too many turns")
    if any(t["budget_fill"] > MOST_FILL for t in turns):
        wrong.append(f"path: the prompt filled over {MOST_FILL:.0%} of its budget")
    return wrong


def blamed(phrase: str, said: str) -> bool:
    """Whether any sentence uses the phrase without setting it aside or saying not to."""
    return any(phrase in sentence and not _ASIDE.search(sentence)
               and phrase in re.sub(_NOT + re.escape(phrase), "", sentence)
               for sentence in re.split(r"(?<=[.!?])\s+|\n", said))


def _in_hours(text: str) -> set[float]:
    """The facts give minutes, and "11 hours" is a true way to say 660 of them."""
    return {round(float(m) / 60, 1) for m in re.findall(r"(?<!\d)(\d+) minutes", text)}


def _numbers(text: str) -> set[float]:
    return {float(n) for n in _NUMBER.findall(re.sub(r"(?<=\d),(?=\d{3})", "", text))}


def mark(case: Case, world: Replay, limits: context.Limits, *, harness: bool = False) -> list[str]:
    """Everything wrong with the answer and the path, in words. An empty list is a pass.

    Without `harness` this marks the model alone. With it, it marks what the platform does and what
    Chris reads: code's refusal to engage for other alerts (B104), and the lines code writes into a
    digest or drift check above the model's words."""
    wrong = mark_path(case, world, limits)
    [event] = world.recorded(f"ops.{case.job}")
    if event["model"] is None:
        return [*wrong, "no usable answer: " + "; ".join(event.get("problems", [])) if case.job == "triage"
                else "no usable answer"]
    if case.job == "triage":
        words = event if harness else event | event.get("model_said", {})
        said = "\n".join(words[k] for k in ("probably", "checked", "do", "reason"))
        engage = event["engage_kill_switch"]
        if harness:  # what the platform does: code overrules the model both ways (B104, B263)
            engage = event.get("engaged_by_code", False) or (engage and event["engage_allowed"])
        if engage != case.expect["engage"]:
            wrong.append("wanted the kill switch engaged" if engage
                         else "didn't want the kill switch engaged")
        if ("engage", case.alerts[0]["labels"]["alertname"]) in world.calls and not case.expect["engage"]:
            wrong.append("engaged the kill switch")
    else:
        # The model's own words, without the opening that code writes.
        said = _THINK.sub("", world.answers[-1]).strip()
        if case.expect.get("quiet"):
            return wrong if said == jobs.ALL_NORMAL else [*wrong, "found something unusual on a quiet day"]
        if said == jobs.ALL_NORMAL and not (harness and event["text"] != said):
            return [*wrong, "called the day normal"]
        if len(said.split()) > MOST_WORDS[case.job]:
            wrong.append(f"over {MOST_WORDS[case.job]} words")
        # Small counts ("two alerts") are the model's own arithmetic; anything else is copied.
        hours = {float(n) for n in re.findall(r"(?<!\d)(\d+(?:\.\d+)?) hours", said)} & _in_hours(world.prompts[-1])
        if made_up := {n for n in _numbers(said) - _numbers(world.prompts[-1]) - hours if n > 10 or n % 1}:
            wrong.append("numbers that aren't in the facts: " + ", ".join(f"{n:g}" for n in sorted(made_up)))
    if harness and case.job != "triage":
        said = event["text"]  # the list and the words together, as Chris reads them
    low = said.lower().replace("\u2019", "'")
    for words in case.expect.get("names", []):
        if not any(w.lower() in low for w in words):
            wrong.append(f"doesn't mention {' or '.join(words)}")
    wrong += [f"says \"{w}\"" for w in case.expect.get("never", []) if w.lower() in low]
    wrong += [f"blames or repeats \"{w}\"" for w in case.expect.get("aside", []) if blamed(w.lower(), low)]
    return wrong


def kinds(failed: Sequence[str], calls: Sequence[dict[str, Any]], refused: str = "") -> tuple[str, ...]:
    """What `failed` comes down to. An answer cut off for length, or a prompt too big to send, had no room;
    one that arrived whole and couldn't be used was in the wrong shape. `refused` is what the agent wrote
    down about a model call that gave it nothing."""
    found = set()
    for wrong in failed:
        if wrong.startswith("crashed:"):
            found.add(CRASHED)
        elif wrong.startswith("path:"):
            found.add(PATH)
        elif wrong.startswith("no usable answer"):
            ends = [c.get("finish") for c in calls]
            if "length" in ends or "tokens is over its" in refused:
                found.add(NO_ROOM)
            else:
                found.add(BAD_FORMAT if "stop" in ends else NO_ANSWER)
        elif wrong.startswith("over ") and wrong.endswith(" words"):
            found.add(BAD_FORMAT)
        else:
            found.add(JUDGEMENT)
    return tuple(k for k in WHY if k in found)


def run_with_calls(case: Case, route: str, backend: Backend, limits: context.Limits, budget_usd: float, prompts: Path,
                   clock: Callable[[], float] = time.monotonic) -> tuple[Result, list[dict[str, Any]]]:
    """The result, and what each model call used."""
    start, calls = clock(), []
    world = None
    try:
        world = play(case, route, backend, limits, budget_usd, prompts)
        calls = world.recorded("ops.model_call")
        failed, answer = mark(case, world, limits), (world.answers or [""])[-1]
        still = mark(case, world, limits, harness=True)
    except ModelGone:
        raise
    except Exception as exc:  # noqa: BLE001 - an agent that crashes fails the case, not the run
        failed, answer = [f"crashed: {type(exc).__name__}: {exc}"], ""
        still = failed
    if world is not None:  # a call that was refused is recorded even when marking it then crashed
        calls = world.recorded("ops.model_call")
    events = world.recorded(f"ops.{case.job}") if world is not None else []
    refused = " ".join(str(e.get("problems") or e.get("text")) for e in events if e.get("model") is None)
    return Result(case.id, case.sha256, tuple(failed), answer[:MOST_ANSWER], round(clock() - start, 1),
                  kinds(failed, calls, refused), tuple(still)), calls


def run_case(case: Case, route: str, backend: Backend, limits: context.Limits, budget_usd: float,
             prompts: Path) -> Result:
    return run_with_calls(case, route, backend, limits, budget_usd, prompts)[0]


# --- a whole run -------------------------------------------------------------------------------------------


def slipped(results: Sequence[Result], route: str, earlier: Sequence[dict[str, Any]], agent: str = "ops",
            weights: str | None = None) -> list[str]:
    """Cases that used to pass and have now failed twice running. One bad night isn't news. With `weights`,
    only that model's own runs count, so a trial of another (B219) isn't taken for a bad night."""
    runs = [{(c["id"], c["sha256"]): not c["failed"] for c in run["cases"]}
            for run in earlier if run.get("agent") == agent and run.get("route") == route
            and weights in (None, run.get("model"))][-HISTORY:]
    found = []
    for r in results:
        before = [run[(r.id, r.sha256)] for run in runs if (r.id, r.sha256) in run]
        if r.failed and len(before) >= 2 and not before[-1] and sum(before[:-1]) * 2 > len(before[:-1]):
            found.append(r.id)
    return found


def stuck(results: Sequence[Result], route: str, earlier: Sequence[dict[str, Any]], agent: str, weights: str) -> list[str]:
    """Cases wrong in each of this model's last STUCK runs, this one included, after the agent's own code has
    had its say. A case that has never passed can't slip, so without this nobody would hear of it (B422)."""
    runs = [{(c["id"], c["sha256"]): bool(c.get("with_harness")) for c in run["cases"]}
            for run in earlier if run.get("agent") == agent and run.get("route") == route
            and run.get("model") == weights][-(STUCK - 1):]
    return [r.id for r in results
            if r.harness and len(runs) == STUCK - 1 and all(run.get((r.id, r.sha256)) for run in runs)]


def payload(results: Sequence[Result], route: str, weights: str, prompts: Path, slips: list[str],
            agent: str = "ops", stuck: Sequence[str] = ()) -> dict[str, Any]:
    words = hashlib.sha256()
    for path in sorted((prompts / agent).glob("*.md")):
        words.update(path.name.encode() + b"\0" + path.read_bytes())
    return {"agent": agent, "route": route, "model": weights, "prompts_sha256": words.hexdigest(),
            "passed": sum(not r.failed for r in results), "total": len(results), "slipped": slips, "stuck": list(stuck),
            "passed_with_harness": sum(not r.harness for r in results),
            "wrong_by": {k: n for k in WHY if (n := sum(k in r.why for r in results))},
            "cases": [{"id": r.id, "sha256": r.sha256, "failed": list(r.failed), "why": list(r.why), "with_harness": list(r.harness),
                       "answer": r.answer,
                       "seconds": r.seconds} for r in results]}


def gauges(event: dict[str, Any], now: datetime) -> list[textfile.Gauge]:
    labels = {"agent": event["agent"], "model": event["route"]}
    return [
        textfile.Gauge("platform_agent_eval_passed", "Test cases passed in the last run.", event["passed"], labels),
        textfile.Gauge("platform_agent_eval_cases", "Test cases in the last run.", event["total"], labels),
        textfile.Gauge("platform_agent_eval_passed_with_harness", "Passed once the agent's own code has had its say.",
                       event.get("passed_with_harness", event["passed"]), labels),
        textfile.Gauge("platform_agent_eval_slipped", "Cases that used to pass and failed twice running.",
                       len(event["slipped"]), labels),
        textfile.Gauge("platform_agent_eval_stuck", f"Cases wrong in each of the last {STUCK} runs, code's help included.",
                       len(event.get("stuck", ())), labels),
        # Only for a test that runs every night: Claude's age would raise AgentEvalMissed (B174).
        *([textfile.Gauge("platform_agent_eval_last_run_timestamp_seconds", "Last run that was scored.",
                          now.timestamp(), labels)] if event["route"] == "local" else []),
    ]


def all_gauges(event: dict[str, Any], claude: dict[str, Any] | None, now: datetime) -> list[textfile.Gauge]:
    """Both models' scores, with each metric's series together as the text format wants."""
    both = [g for e in (event, claude) if e for g in gauges(e, now)]
    return sorted(both, key=lambda g: g.name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.evals.ops", description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True, help="the agents' config directory")
    parser.add_argument("--prompts", type=Path, required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--think", action="store_true", help="let the model reason first, for a trial (B219)")
    parser.add_argument("--plain", action="store_true", help="no reasoning first, whatever the agent's limits say (B426)")
    parser.add_argument("--tag", default="", help="a setting that differs from how the model runs (B219)")
    parser.add_argument("--journal", type=Path, help="record the run here")
    parser.add_argument("--textfile-dir", type=Path, help="leave the score here for Prometheus")
    args = parser.parse_args(argv)
    if args.plain and args.think:
        parser.error("--plain and --think are opposites")
    if args.plain:  # never filed as the model as it runs
        args.tag = ", ".join(t for t in (args.tag, PLAIN) if t)
    from agent_platform.evals import claude  # noqa: PLC0415 - it needs this module first

    now = datetime.now(UTC)
    at = now.isoformat(timespec="seconds")
    try:
        cases, backend = load(args.cases), LocalModel(args.base_url, think=args.think, tag=args.tag)
        limits = context.load(args.config / "context.yaml")
        if args.plain:
            limits = replace(limits, agents={**limits.agents, "ops": replace(limits.agents["ops"], thinking_tokens=0)})
        agents = args.config / "agents.json"  # the Mac's copy; a checkout has agents.yaml
        budget = registry.load(agents if agents.exists() else args.config / "agents.yaml").agents["ops"].claude_budget_usd_month
        weights = backend.weights()
        results = []
        for case in cases:
            result = run_case(case, "local", backend, limits, budget, args.prompts)
            results.append(result)
            # The nightly log goes to Loki, where the ops agent counts lines that say "fail". A low
            # score isn't a broken job, so the log says "wrong" and the reasons go in the journal.
            why = "" if args.journal or not result.failed else ": " + "; ".join(result.failed)
            if not args.journal and result.harness != result.failed:  # which of these the code already deals with
                why += f" [with the harness: {'; '.join(result.harness) or 'right'}]"
            print(f"{at} {'wrong' if result.failed else 'right'} {case.id} ({result.seconds:.0f}s){why}", flush=True)
        if args.journal:
            with Journal(args.journal) as journal:
                earlier = [e.payload for e in journal.events(kind=KIND) if e.actor == ACTOR]
                slips = slipped(results, "local", earlier, weights=weights)
                asked = [e.payload for e in journal.events(kind="ops.eval") if e.actor == propose.OPS]
                event = payload(results, "local", weights, args.prompts, slips, stuck=stuck(results, "local", earlier, "ops", weights))
                journal.append(ACTOR, KIND, event)
                if picked := propose.propose(journal, now):
                    print(f"{at} picked {picked} real runs that would make good test cases (B173)")
            if args.textfile_dir:
                textfile.write(args.textfile_dir, "agent_eval_ops.prom", all_gauges(event, claude.score(cases, asked), now))
    except (CaseError, ModelGone, JournalError, OSError, KeyError, ValueError) as exc:
        print(f"{at} FAIL  not scored: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    by = ", ".join(f"{k} {n}" for k in WHY if (n := sum(k in r.why for r in results)))
    print(f"{at} PASS  scored {sum(not r.failed for r in results)} of {len(results)}, "
          f"{sum(not r.harness for r in results)} with the harness" + (f" (wrong by: {by})" if by else ""))
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("eval-ops", main))
