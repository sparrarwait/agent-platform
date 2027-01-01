"""Whether a timed job of the Mac's is over, for the installer and the model trial to ask in the same way.

A job is over once it is not running and has finished successfully. launchd says the first. The second is the line
that every run leaves in jobs.log (B250). Standard library only: the installer runs before anything is installed.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

PREFIX = "dev.agent-platform."
LOG = Path("/var/log/agent-platform/jobs.log")
TAIL = 500_000  # bytes. The jobs that run every minute fill the log, and a day's worth is well inside this
EARLY = timedelta(minutes=1)  # the log keeps whole seconds, and the clock may be a little out


def is_running(printed: str) -> bool:
    """From what `launchctl print` says about a job."""
    return bool(re.search(r"^\s*state = running", printed, re.MULTILINE))


def finished_since(name: str, since: datetime, log: Path = LOG) -> bool:
    """Whether a run that began at or after `since` ended well. A log that can't be read says no."""
    try:
        with log.open("rb") as held:
            held.seek(max(0, log.stat().st_size - TAIL))
            lines = held.read().decode(errors="replace").splitlines()
    except OSError:
        return False
    for text in reversed(lines):
        try:
            run = json.loads(text)
            if run["job"] == name and run["exit"] == 0 \
                    and datetime.fromisoformat(run["at"]) - timedelta(seconds=run["seconds"]) >= since - EARLY:
                return True
        except (ValueError, KeyError, TypeError):
            continue  # a line cut in half by the tail, or not a run's
    return False
