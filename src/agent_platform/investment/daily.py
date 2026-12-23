"""The daily Trading 212 demo check, from the Mac's side (decision B160).

launchd starts this at 06:30. It starts the execution agent's container for one run, then reads
the journal, not the container's word, to see what happened:

- `execution` is switched off in the registry (B165), or today is already clean: nothing to do.
- The kill switch is on: start nothing, and look again in an hour.
- The account didn't match: a person has to look, so stop until tomorrow.
- Anything else went wrong (the network, the gateway, Trading 212): try again in an hour.

With `--orders` it is the second job, for practice orders (B193): it starts the same container when
a plan is waiting, and otherwise does nothing.

"Again in an hour" is exit code 1, which launchd retries (investment-check.plist.j2). It leaves
the results for Prometheus, so a check that fails or never runs shows in the daily digest.

    python -m agent_platform.investment.daily --registry ... --journal ... --killswitch ... \\
        --agents-dir ... --docker-compose ... --textfile-dir ...
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from agent_platform.appliance import killswitch
from agent_platform.host import textfile
from agent_platform.identity import registry
from agent_platform.identity.agentcerts import REQUEST
from agent_platform.journal import Journal

from . import practice
from .orderguard import EXECUTION
from .reconcile import CLEAN, HALTED
from .run import RUN

SCHEDULER = "spiffe://platform/system/scheduler"
BOOK = "demo"
UK = ZoneInfo("Europe/London")
TIMEOUT = 900


def uk_day(at: str) -> date:
    return datetime.fromisoformat(at).astimezone(UK).date()


def clean_days(journal: Journal, book: str = BOOK) -> tuple[int, str | None, bool]:
    """Days with a clean check since the last mismatch, when the last clean one was, and
    whether the newest check was a mismatch. Several clean checks in one day count once."""
    days: set[date] = set()
    last, mismatch = None, False
    for event in sorted((e for kind in (CLEAN, HALTED) for e in journal.events(kind=kind)), key=lambda e: e.seq):
        if event.payload.get("book") != book:
            continue
        mismatch = event.kind == HALTED
        if mismatch:
            days.clear()
        else:
            days.add(uk_day(event.at))
            last = event.at
    return len(days), last, mismatch


def start_container(docker_compose: str, agents_dir: Path, agent: str = "execution", timeout: int = TIMEOUT) -> int:
    """One run of an agent that isn't always up. The container is gone when this returns."""
    try:
        return subprocess.run(  # noqa: S603 - fixed argv
            [docker_compose, "--project-directory", str(agents_dir), "run", "--rm", "--no-deps", "-T", agent],
            cwd=agents_dir, env={**os.environ, "PLATFORM_UID": str(os.getuid())}, timeout=timeout, check=False,
        ).returncode
    finally:
        # Its key went with it, so stop the issuer renewing a certificate nobody can use.
        (agents_dir / agent / "identity" / "request" / REQUEST).unlink(missing_ok=True)


def check(journal: Journal, engaged: Callable[[], bool], start: Callable[[], int],
          now: Callable[[], datetime] = lambda: datetime.now(UTC), orders: bool = False) -> tuple[int, str]:
    """Run today's check if it is due, or the plan that is waiting. Returns the exit code and a line for the log."""
    _, last, mismatch = clean_days(journal)
    if orders:
        if practice.waiting(journal, now()) is None:
            return 0, "no practice plan is waiting"
    elif last and not mismatch and uk_day(last) == now().astimezone(UK).date():
        return 0, "already clean today"
    if engaged():
        return 1, "the kill switch is on, so nothing was started"
    before, _ = journal.head()
    try:
        code = f"exit code {start()}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        code = type(exc).__name__
    runs = [e for e in journal.events(since=before, kind=RUN) if e.actor == EXECUTION]
    if not runs:
        if engaged():
            return 1, "the kill switch was turned on during the check"
        reason = f"the execution agent recorded nothing ({code})"
        journal.append(SCHEDULER, RUN, {"venue": BOOK, "book": BOOK, "outcome": "halted", "reason": reason,
                                        "steps": [], "orders": []})
        return 1, f"HALTED  {reason}"
    outcome, reason = runs[-1].payload["outcome"], runs[-1].payload.get("reason")
    if outcome == "ok":
        return 0, f"clean: {clean_days(journal)[0]} day(s) in a row"
    if any(e.actor == EXECUTION for e in journal.events(since=before, kind=HALTED)):
        return 0, f"MISMATCH, a person needs to look: {reason}"
    return 1, f"HALTED  {reason}"


def record(directory: Path, journal: Journal, now: float) -> None:
    days, last, mismatch = clean_days(journal)
    gauges = [
        textfile.Gauge("platform_investment_check_last_attempt_timestamp_seconds",
                       "When the daily Trading 212 demo check last looked.", now),
        textfile.Gauge("platform_investment_check_clean_days",
                       "Days with a clean demo check since the last mismatch.", float(days)),
        textfile.Gauge("platform_investment_check_mismatch",
                       "1 when the newest demo check found the account different from the journal.", float(mismatch)),
    ]
    if last:
        gauges.append(textfile.Gauge("platform_investment_check_last_clean_timestamp_seconds",
                                     "When the demo account last matched the journal.",
                                     datetime.fromisoformat(last).timestamp()))
    textfile.write(directory, "investment_check.prom", gauges)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.investment.daily", description=__doc__.splitlines()[0])
    for name in ("registry", "journal", "killswitch", "agents-dir", "textfile-dir"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--docker-compose", default="docker-compose")
    parser.add_argument("--orders", action="store_true", help="only start if a practice plan is waiting")
    args = parser.parse_args(argv)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    listed = registry.load(args.registry)
    if args.orders and not listed.broker_gateway.orders_on:
        print(f"{stamp} practice orders are switched off", flush=True)
        return 0
    if listed.get("execution") is None:
        print(f"{stamp} execution is switched off, so there is no check", flush=True)
        return 0  # and no metrics, so the alert stays quiet until it is switched on
    with Journal(args.journal) as journal:
        code, line = check(journal, lambda: killswitch.is_engaged(args.killswitch),
                           lambda: start_container(args.docker_compose, args.agents_dir), orders=args.orders)
        print(f"{stamp} {line}", flush=True)
        record(args.textfile_dir, journal, time.time())
    return code


if __name__ == "__main__":
    sys.exit(main())
