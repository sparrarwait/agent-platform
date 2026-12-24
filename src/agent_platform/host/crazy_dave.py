"""Crazy Dave's weekly run, from the Mac's side (decision B200).

launchd starts this at 08:00 on Saturdays, and at boot in case that was missed. It starts the
agent's container for one run, so the agent takes no memory and holds no certificate for the rest
of the week, then looks in the journal for this week's list:

- `crazy-dave` is switched off in the registry (B165), or the list is written: nothing to do.
- The kill switch is on, or the run wrote no list: look again in an hour.

"Again in an hour" is exit code 1, which launchd retries (crazy-dave.plist.j2).

    python -m agent_platform.host.crazy_dave --registry ... --journal ... --killswitch ... \\
        --agents-dir ... --docker-compose ...
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from agent_platform.agents.crazy_dave.jobs import LIST, NAME, last_due
from agent_platform.appliance import killswitch
from agent_platform.host import runs
from agent_platform.identity import registry
from agent_platform.investment.daily import start_container
from agent_platform.journal import Event, Journal

DAVE = f"spiffe://platform/agent/{NAME}"
TIMEOUT = 7200  # it reads up to 160 posts, one at a time


def this_weeks(journal: Journal, now: datetime) -> Event | None:
    due = last_due(now)
    written = [e for e in journal.events(kind=LIST) if e.actor == DAVE and datetime.fromisoformat(e.at) >= due]
    return written[-1] if written else None


def check(journal: Journal, engaged: Callable[[], bool], start: Callable[[], int],
          now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> tuple[int, str]:
    """Run this week's hunt if it is due. Returns the exit code and a line for the log."""
    if this_weeks(journal, now()):
        return 0, "already done this week"
    if engaged():
        return 1, "the kill switch is on, so nothing was started"
    try:
        code = f"exit code {start()}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        code = type(exc).__name__
    if event := this_weeks(journal, now()):
        return 0, f"{event.payload.get('read')} posts read, {event.payload.get('ideas')} ideas kept"
    return 1, f"FAILED  no list was written ({code})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.crazy_dave", description=__doc__.splitlines()[0])
    for name in ("registry", "journal", "killswitch", "agents-dir"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--docker-compose", default="docker-compose")
    args = parser.parse_args(argv)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    if registry.load(args.registry).get(NAME) is None:
        print(f"{stamp} {NAME} is switched off, so nothing was read", flush=True)
        return 0
    with Journal(args.journal) as journal:
        code, line = check(journal, lambda: killswitch.is_engaged(args.killswitch),
                           lambda: start_container(args.docker_compose, args.agents_dir, NAME, TIMEOUT))
    print(f"{stamp} {line}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(runs.measured("crazy-dave", main))
