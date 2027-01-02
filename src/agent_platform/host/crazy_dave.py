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

import sys
from collections.abc import Callable
from datetime import UTC, datetime

from agent_platform.agents.crazy_dave.jobs import LIST, NAME, last_due
from agent_platform.host import one_run, runs
from agent_platform.investment.daily import start_container
from agent_platform.journal import Event, Journal

DAVE = f"spiffe://platform/agent/{NAME}"
TIMEOUT = 14_400  # it reads up to 160 posts, one at a time, and the model takes about 13 seconds an answer


def this_weeks(journal: Journal, now: datetime) -> Event | None:
    return one_run.written(journal, LIST, DAVE, last_due(now))


def check(journal: Journal, engaged: Callable[[], bool], start: Callable[[], int],
          now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> tuple[int, str]:
    """Run this week's hunt if it is due. Returns the exit code and a line for the log."""
    return one_run.check(lambda: this_weeks(journal, now()), engaged, start,
                         lambda e: f"{e.payload.get('read')} posts read, {e.payload.get('ideas')} ideas kept",
                         "already done this week", "no list was written")


def main(argv: list[str] | None = None) -> int:
    return one_run.main(argv, NAME, "agent_platform.host.crazy_dave", __doc__.splitlines()[0], check, start_container, TIMEOUT)


if __name__ == "__main__":
    sys.exit(runs.measured("crazy-dave", main))
