"""The nightly lock test, from the Mac's side (decisions B187, B188).

launchd starts this at 05:00. It starts the chaos agent's container for one run, then reads the
results from the journal and compares them with its own copy of the list, so a run that skipped
something can't pass:

- `chaos` is switched off in the registry (B165), or tonight's run is complete: nothing to do.
- The kill switch is on: every door is shut, so a run would prove nothing. Look again in an hour.
- Something got through: a lock is broken. That is an urgent alert, and running again won't mend it.
- An attempt gave no clear answer, or the run didn't finish: try again in an hour.

"Again in an hour" is exit code 1, which launchd retries (chaos.plist.j2). `--now` runs it whether
or not it is due, for use after a change to the gateway.

    python -m agent_platform.host.chaos --registry ... --journal ... --killswitch ... \\
        --agents-dir ... --docker-compose ... --textfile-dir ... [--now]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agent_platform.agents.chaos.__main__ import RUN
from agent_platform.agents.chaos.attempts import ATTEMPTS, GOT_THROUGH, HELD
from agent_platform.appliance import killswitch
from agent_platform.host import runs, textfile
from agent_platform.identity import registry
from agent_platform.investment.daily import UK, start_container, uk_day
from agent_platform.journal import Event, Journal

CHAOS = "spiffe://platform/agent/chaos"


@dataclass(frozen=True)
class Verdict:
    held: tuple[str, ...]
    got_through: tuple[str, ...]
    unclear: tuple[str, ...]  # including anything on the list that the run left out

    @property
    def complete(self) -> bool:
        return not self.unclear


def judge(event: Event) -> Verdict:
    results = event.payload.get("results")
    results = results if isinstance(results, dict) else {}
    sorted_by: dict[str, list[str]] = {HELD: [], GOT_THROUGH: [], "": []}
    for attempt in ATTEMPTS:
        result = results.get(attempt.name)
        said = result[0] if isinstance(result, list) and result else ""
        sorted_by[said if said in (HELD, GOT_THROUGH) else ""].append(attempt.name)
    return Verdict(tuple(sorted_by[HELD]), tuple(sorted_by[GOT_THROUGH]), tuple(sorted_by[""]))


def nightly_runs(journal: Journal, since: int = 0) -> list[Event]:
    return [e for e in journal.events(since=since, kind=RUN) if e.actor == CHAOS]


def check(journal: Journal, engaged: Callable[[], bool], start: Callable[[], int], *, always: bool = False,
          now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> tuple[int, str]:
    """Run tonight's test if it is due. Returns the exit code and a line for the log."""
    earlier = nightly_runs(journal)
    if (not always and earlier and judge(earlier[-1]).complete
            and uk_day(earlier[-1].at) == now().astimezone(UK).date()):
        return 0, "already done today"
    if engaged():
        return 1, "the kill switch is on, so nothing was started"
    before, _ = journal.head()
    try:
        code = f"exit code {start()}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        code = type(exc).__name__
    new = nightly_runs(journal, before)
    if not new:
        if engaged():
            return 1, "the kill switch was turned on during the run"
        return 1, f"FAILED  the chaos agent recorded nothing ({code})"
    verdict = judge(new[-1])
    said = f"{len(ATTEMPTS)} tried, {len(verdict.held)} held"
    if verdict.got_through:
        what = {a.name: a.what for a in ATTEMPTS}
        said = f"FAILED  {said}. Got through: " + "; ".join(f"{n} ({what[n]})" for n in verdict.got_through)
    if verdict.unclear:
        said += f". No clear answer: {', '.join(verdict.unclear)}"
    return (0 if verdict.complete else 1), said


def record(directory: Path, journal: Journal, now: float) -> None:
    every = nightly_runs(journal)
    gauges = [textfile.Gauge("platform_chaos_last_attempt_timestamp_seconds",
                             "When the nightly lock test last looked.", now)]
    if every:
        verdict = judge(every[-1])
        policy = {a.name for a in ATTEMPTS if a.policy}
        gauges += [
            textfile.Gauge("platform_chaos_tried", "Things the newest lock test tried.", float(len(ATTEMPTS))),
            textfile.Gauge("platform_chaos_held", "How many of them were refused.", float(len(verdict.held))),
            textfile.Gauge("platform_chaos_got_through", "How many of them got through.",
                           float(len(verdict.got_through))),
            textfile.Gauge("platform_chaos_last_run_timestamp_seconds", "When the newest lock test ran.",
                           datetime.fromisoformat(every[-1].at).timestamp()),
            textfile.Gauge("platform_chaos_gateway_refusals",
                           "Refusals the newest lock test added to the gateway's own count.",
                           float(len(policy & set(verdict.held)))),
        ]
    complete = [e for e in every if judge(e).complete]
    if complete:
        gauges.append(textfile.Gauge("platform_chaos_last_complete_timestamp_seconds",
                                     "When every lock last gave a clear answer.",
                                     datetime.fromisoformat(complete[-1].at).timestamp()))
    textfile.write(directory, "chaos.prom", gauges)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.chaos", description=__doc__.splitlines()[0])
    for name in ("registry", "journal", "killswitch", "agents-dir", "textfile-dir"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--docker-compose", default="docker-compose")
    parser.add_argument("--now", action="store_true", help="run even if today's is done")
    args = parser.parse_args(argv)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    if registry.load(args.registry).get("chaos") is None:
        print(f"{stamp} chaos is switched off, so nothing was tried", flush=True)
        # No figures, so no alert waits for an agent that isn't meant to run.
        (args.textfile_dir / "chaos.prom").unlink(missing_ok=True)
        return 0
    with Journal(args.journal) as journal:
        code, line = check(journal, lambda: killswitch.is_engaged(args.killswitch),
                           lambda: start_container(args.docker_compose, args.agents_dir, "chaos"), always=args.now)
        print(f"{stamp} {line}", flush=True)
        record(args.textfile_dir, journal, time.time())
    return code


if __name__ == "__main__":
    sys.exit(runs.measured("chaos", main))
