"""The model scout's monthly run, from the Mac's side (decision B218).

launchd starts this at 10:00 on the 2nd of the month, and at boot in case that was missed. It
starts the agent's container for one run, so the agent takes no memory and holds no certificate for
the rest of the month, then looks in the journal for this month's report:

- `model-scout` is switched off in the registry (B165), or the report is written: nothing to do.
- The kill switch is on, or the run wrote no report: look again in an hour.

"Again in an hour" is exit code 1, which launchd retries (model-scout.plist.j2).

    python -m agent_platform.host.model_scout --registry ... --journal ... --killswitch ... \\
        --agents-dir ... --docker-compose ...
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import UTC, datetime

from agent_platform.agents.model_scout.jobs import NAME, REPORT, last_due
from agent_platform.host import one_run, runs
from agent_platform.investment.daily import start_container
from agent_platform.journal import Event, Journal

SCOUT = f"spiffe://platform/agent/{NAME}"
TIMEOUT = 3600  # it reads up to 12 pages, one at a time


def this_months(journal: Journal, now: datetime) -> Event | None:
    return one_run.written(journal, REPORT, SCOUT, last_due(now))


def check(journal: Journal, engaged: Callable[[], bool], start: Callable[[], int],
          now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> tuple[int, str]:
    """Run this month's look if it is due. Returns the exit code and a line for the log."""
    return one_run.check(lambda: this_months(journal, now()), engaged, start,
                         lambda e: f"{len(e.payload['candidates'])} models passed the checks, "
                                   f"{sum(c['picked'] for c in e.payload['candidates'])} suggested for a trial",
                         "already done this month", "no report was written")


def main(argv: list[str] | None = None) -> int:
    return one_run.main(argv, NAME, "agent_platform.host.model_scout", __doc__.splitlines()[0], check, start_container, TIMEOUT)


if __name__ == "__main__":
    sys.exit(runs.measured("model-scout", main))
