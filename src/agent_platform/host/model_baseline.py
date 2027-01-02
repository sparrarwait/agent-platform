"""The baseline that new local models are measured against (decision B426).

    ./scripts/model-trial.sh baseline

1. The model in use, then every candidate in the registry, sits the same tests under today's settings.
2. Each sits the ops days once more with no reasoning first, and the better of its two ops scores counts.
   The room for reasoning was sized on the model in use. Another model can reason past it and never answer,
   which says nothing about its judgement.
3. The best two that did better than the model in use, or came closest to it, sit the harness beside it:
   every agent's job through the platform's own code, three rounds each. One that did better on the ops days
   with no reasoning sits the harness's ops job again that way, and that is the ops score that is kept.
4. The scores go to the journal as one event, which is the baseline.

It is one command that needs no watching. When a job that needs the usual model is near, it waits with that model
back in place. Each finished part is kept for a week, so running it again after a stop carries on from there.
Nothing here changes which model the agents use.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.journal import Event, Journal, JournalError

ACTOR, PART, RESULT = "spiffe://platform/system/model-trial", "model.baseline_part", "model.baseline"
TESTS, OPS, HARNESS, PLAIN = "tests", "ops", "harness", "harness ops, no reasoning"
FINALISTS = 2
TESTED = ("ops", "crazy-dave", "news")  # the agents whose own tests are in the first stage
# The first stage of 31 December 2026 was finished, and then a test file left behind by an older install stopped the harness.
# Its scores were filed under a version that counted that file. They hold while the questions are still the same ones:
# the version of those, then from when and until when. Worth nothing after a week (`KEPT`), so remove it then.
FIRST_NIGHT = ("1668057fdd91d988", "2026-12-31T17:00", "2026-12-31T22:00")
KEPT = timedelta(days=7)
NEEDED = {TESTS: timedelta(hours=2), OPS: timedelta(hours=1), HARNESS: timedelta(hours=4), PLAIN: timedelta(hours=1)}  # clear of the agents' jobs; the harness is three rounds
WAIT, LONGEST_WAIT = 60, timedelta(hours=18)  # seconds between looks, and how long before it gives up
_ALONE = re.compile(r"(\d{1,6})/(\d{1,6}) passed, p50 ([\d.]{1,9})s")
_AGENTS = re.compile(r"(\d{1,6}) of (\d{1,6})")
_OPS = re.compile(r"PASS  scored (\d{1,6}) of (\d{1,6})")
_JOB = re.compile(r"^(PASS|not yet)  ([\w-]+): ([\d, ]+) of (\d+) \(needs")


@dataclass(frozen=True)
class Tested:
    """One model's first stage."""

    label: str
    right: int
    total: int
    seconds: float  # the middle time to answer, over the general tests
    held_gb: float | None
    ops: int = 0  # of `right`, the ops days, with the room to reason that the agent has
    ops_plain: int | None = None  # the same days with no reasoning. `right` counts the better of the two


def tested(label: str, lines: Sequence[str], held_gb: float | None) -> Tested | None:
    """Added up from the tests' own last lines. None if any was missing, because then the totals don't compare."""
    general = [m for line in lines if (m := _ALONE.search(line))]
    agents = [(int(r), int(t)) for line in lines if "PASS  scored " in line for r, t in _AGENTS.findall(line.split("PASS  scored ")[1])]
    if len(general) != 3 or len(agents) != 3:  # the short, exact and long questions; then ops, crazy-dave and news
        return None
    pairs = [(int(m[1]), int(m[2])) for m in general] + agents
    return Tested(label, sum(r for r, _ in pairs), sum(t for _, t in pairs), sum(float(m[3]) for m in general) / 3, held_gb, agents[0][0])


def fairer(one: Tested, lines: Sequence[str]) -> Tested | None:
    """With the ops days sat again with no reasoning. None if that run gave no score."""
    found = [m for line in lines if (m := _OPS.search(line))]
    if len(found) != 1:
        return None
    plain = min(int(found[0][1]), int(found[0][2]))
    return replace(one, right=one.right - one.ops + max(one.ops, plain), ops_plain=plain)


def best(found: Sequence[Tested], in_use: str) -> list[str]:
    """The model in use, then the best two others. Of two with the same score, the quicker wins, then the lighter (B219)."""
    others = sorted((t for t in found if t.label != in_use), key=lambda t: (-t.right / t.total, t.seconds, t.held_gb or 99))
    return [in_use, *(t.label for t in others[:FINALISTS])]


def jobs(lines: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Each job's score in every round, from the harness's report."""
    found = [m for line in lines if (m := _JOB.match(line.strip()))]
    return {m[2]: {"rounds": [int(n) for n in m[3].split(",")], "of": int(m[4]), "passes": m[1] == "PASS"} for m in found}


def harness_test(python: str, folder: Path, port: int, plain: bool = False) -> list[str]:
    return [python, "-E", "-s", "-m", "agent_platform.evals.harness", "--config", str(folder / "config"),
            "--prompts", str(folder / "prompts"), "--base-url", f"http://127.0.0.1:{port}", *(["--job", "ops", "--plain"] if plain else [])]


def version(folder: Path, stage: str = HARNESS) -> str:
    """Of the questions, the prompts and the limits on reading. A score made with others doesn't count. The first stage
    reads less than the harness does, so a change to the harness's own cases doesn't cost its scores."""
    agents = ("config/context.yaml", "config/*eval*.yaml", *(f"prompts/{name}/**/*.md" for name in TESTED))
    days = ("config/context.yaml", "config/ops-eval.yaml", "prompts/ops/**/*.md")
    read = {TESTS: agents, OPS: days, PLAIN: days,
            HARNESS: (*agents, "config/evals/*.yaml", "prompts/**/*.md")}[stage]
    found = hashlib.sha256()
    for path in sorted({p for g in read for p in folder.glob(g)}):
        found.update(f"{path.relative_to(folder)}\n".encode() + path.read_bytes())
    return found.hexdigest()[:16]


class Kept:
    """What an earlier run finished, by the exact weights, so a stop costs one model's time and not the night's."""

    def __init__(self, path: Path, versions: dict[str, str]) -> None:
        self.path, self.versions = path, versions

    def _same(self, event: Event, stage: str) -> bool:
        return event.payload["version"] == self.versions[stage] or (
            stage == TESTS and self.versions[TESTS] == FIRST_NIGHT[0] and FIRST_NIGHT[1] <= event.at < FIRST_NIGHT[2])

    def find(self, stage: str, weights: str) -> dict[str, Any] | None:
        since = datetime.now(UTC) - KEPT
        with Journal(self.path) as journal:
            held = [e.payload for e in journal.events(kind=PART) if e.actor == ACTOR and datetime.fromisoformat(e.at) >= since
                    and (e.payload["stage"], e.payload["weights"]) == (stage, weights) and self._same(e, stage)]
        return held[-1] if held else None

    def took(self, stage: str, weights: str) -> float | None:
        """How long this stage of this model took the last time it finished, whatever the questions were then."""
        with Journal(self.path) as journal:
            held = [e.payload["seconds"] for e in journal.events(kind=PART) if e.actor == ACTOR and "seconds" in e.payload
                    and (e.payload["stage"], e.payload["weights"]) == (stage, weights)]
        return held[-1] if held else None

    def add(self, kind: str, what: dict[str, Any]) -> None:
        with Journal(self.path) as journal:
            journal.append(ACTOR, kind, {**what, "version": self.versions[what.get("stage", HARNESS)]})


def wait(due: Callable[[timedelta], str | None], need: timedelta, sleep: Callable[[float], None], say: Callable[[str], None]) -> bool:
    """Until nothing that needs the usual model is near. The usual model is answering all the while."""
    told = ""
    for _ in range(int(LONGEST_WAIT.total_seconds() // WAIT)):
        why = due(need)
        if why is None:
            return True
        if why != told:
            say(f"Waiting: {why}.")
            told = why
        sleep(WAIT)
    return False


@dataclass(frozen=True)
class Ran:
    """One stage of one model."""

    scored: bool
    back: bool  # the usual model is answering again
    lines: list[str]  # what the tests said, or why there was none
    held_gb: float | None = None
    started: bool = True


def last_time(seconds: float | None) -> str:
    return "It hasn't been timed before." if seconds is None else f"It took {max(1, round(seconds / 60))} min last time."


def sit(variants: Sequence[Any], in_use: str, kept: Kept, run: Callable[[Any, str], Ran],
        ready: Callable[[str], bool], say: Callable[[str], None], missing: Sequence[str] = (),
        clock: Callable[[], float] = time.monotonic) -> tuple[bool, list[str]]:
    """Both stages. `run` tests one model, and `ready` waits until a stage may start. A model that won't start is a result
    too, and the baseline says so. Returns whether the baseline is whole, and the summary."""
    told: list[str] = []
    found: list[Tested] = []
    failed: dict[str, str] = {}
    good = not missing

    def part(variant: Any, stage: str) -> tuple[dict[str, Any] | None, bool]:
        if held := kept.find(stage, variant.weights):
            say(f"{variant.label}: {stage} done in an earlier run.")
            return held, True
        say(f"{variant.label}: {stage} next. {last_time(kept.took(stage, variant.weights))}")
        if variant.label != in_use and not ready(stage):
            told.append(f"{variant.label}: no clear time was found for the {stage}")
            return None, True
        began = clock()
        ran = run(variant, stage)
        what = {"stage": stage, "label": variant.label, "weights": variant.weights, "lines": ran.lines, "held_gb": ran.held_gb,
                "seconds": round(clock() - began)}
        if ran.scored:
            kept.add(PART, what)
            return what, ran.back
        told.extend([f"{variant.label}: {stage} not scored", *(f"    {line}" for line in ran.lines)])
        if not ran.started:
            failed[variant.label] = " ".join(ran.lines)
        return None, ran.back

    def stop() -> tuple[bool, list[str]]:
        return False, [*told, "Stopped, because the usual model isn't answering."]

    for variant in variants:
        what, back = part(variant, TESTS)
        one = tested(variant.label, what["lines"], what["held_gb"]) if what else None
        if one:
            found.append(one)
            memory = f"{one.held_gb} GB held" if one.held_gb is not None else "memory not measured"
            told.append(f"{one.label}: {one.right} of {one.total}, {one.seconds:.1f} s an answer, {memory}")
        good = good and (one is not None or variant.label in failed)
        if not back:
            return stop()
    if in_use not in {t.label for t in found}:
        return False, [*told, "The model in use wasn't scored, so there is nothing to compare with yet. Run the same command again."]
    by_label, results = {v.label: v for v in variants}, {}
    for at, one in enumerate(found):  # before the finalists are chosen, so that a fault in the set-up doesn't choose them
        what, back = part(by_label[one.label], OPS)
        fair = fairer(one, what["lines"]) if what else None
        if fair:
            found[at] = fair
            told.append(f"{fair.label}, ops days: {fair.ops_plain} right with no reasoning, {fair.ops} with it. "
                        f"The better one counts: {fair.right} of {fair.total}")
        good = good and fair is not None
        if not back:
            return stop()
    for label in best(found, in_use):
        what, back = part(by_label[label], HARNESS)
        if what:
            results[label] = jobs(what["lines"])
        one = next(t for t in found if t.label == label)
        if what and back and one.ops_plain is not None and one.ops_plain > one.ops:
            again, back = part(by_label[label], PLAIN)
            fair_ops = jobs(again["lines"]).get("ops") if again else None
            if fair_ops:
                results[label]["ops"] = {**fair_ops, "no_reasoning": True}
            good = good and fair_ops is not None
        if what:
            told.append(f"{label}, harness: " + "; ".join(
                f"{name}{' with no reasoning' if j.get('no_reasoning') else ''} {', '.join(map(str, j['rounds']))} of {j['of']}"
                f"{'' if j['passes'] else ' (not yet)'}" for name, j in results[label].items()))
        good = good and what is not None
        if not back:
            return stop()
    if good:
        kept.add(RESULT, {"in_use": in_use, "models": [{**t.__dict__, "weights": by_label[t.label].weights} for t in found], "harness": results, "did_not_start": failed})
        told.append("Saved as the baseline.")
    else:
        told.append("Not saved as the baseline, because something is missing. Running the same command again does only what is missing.")
    return good, told


def main_part(mt: Any, mac: Any, variants: Sequence[Any], plist: dict[str, Any], args: Any, slots: list[Any], missing: Sequence[str]) -> tuple[bool, list[str]]:
    """The two stages on the Mac itself. `mt` is the model trial, whose way of swapping models this uses."""
    usual = plist["ProgramArguments"][2]
    mac.quiet = mt.RETEST_QUIET
    log = Path("/var/log/agent-platform/model-trial.log")

    def run(variant: Any, stage: str) -> Ran:
        own = variant.weights == usual
        port = 8000 if own else mt.PORT
        tests = ([harness_test(sys.executable, args.harness, port, plain=stage == PLAIN)] if stage in (HARNESS, PLAIN)
                 else mt.tests_for(sys.executable, variant, port, args, plain_ops=stage == OPS))
        mac.scored, mac.held_gb = [], None
        try:
            if own:
                mac.say(f"Testing {variant.label}, the model in use, where it is.")
                ran, back = sum(mac.run(t) == 0 for t in tests), mac.served(8000) == usual
                if pid := mac.usual_pid():
                    mac.measure(pid)
            else:
                ran, back = mt.trial(mac, usual, mt.candidate_command(plist, variant.weights), tests, log)
        except mt.TrialError as exc:
            return Ran(False, mac.served(8000) == usual, [str(exc)], started=not isinstance(exc, mt.NotStarted))
        return Ran(ran == len(tests), back, list(mac.scored), mac.held_gb)

    # Hours of tests are for nothing if the harness can't read its own cases, so that is seen to first.
    mac.scored = []
    if mac.run([*harness_test(sys.executable, args.harness, 8000), "--check"]):
        return False, ["Nothing was tested, because the harness can't read its cases:", *(f"    {line}" for line in mac.scored)]

    def ready(stage: str) -> bool:
        return wait(lambda need: mac.clash(slots, need), NEEDED[stage], mac.sleep, mac.say)

    try:
        return sit(variants, next(v.label for v in variants if v.weights == usual), Kept(args.journal, {s: version(args.harness, s) for s in NEEDED}), run, ready, mac.say, missing)
    except (JournalError, sqlite3.Error, OSError) as exc:
        return False, [f"The journal couldn't be used: {exc}. Running the same command again carries on."]
