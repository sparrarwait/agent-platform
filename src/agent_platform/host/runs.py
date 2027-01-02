"""One line for each run of a scheduled job: how long it took and what it used (decision B250).

Every job launchd starts by the clock runs its `main` through `measured`. The lines go in one log,
which Alloy ships to Loki and the daily summary reads (telemetry_day.py):

    {"at": "...", "cpu_seconds": 1.2, "exit": 0, "job": "backup", "memory_mb": 48.1, "seconds": 9.4, "where": "mac"}

A line never says "failed": the exit code does. The `ops` digest searches the logs for that word, and
a job that goes wrong has already said so in its own log.

A run that is killed outright leaves no line. Measuring never stops a job or changes its exit code.
Standard library only: the heartbeat and the attestation run without the platform's packages.
"""

from __future__ import annotations

import json
import os
import resource
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

# The playbook makes it, because only root can add a file to its folder.
LOG = Path("/var/log/agent-platform/jobs.log")
MB = 1024 * 1024


def line(job: str, where: str, at: datetime, seconds: float, cpu_seconds: float, memory_bytes: float,
         exit_code: int | None) -> str:
    return json.dumps({
        "at": at.astimezone(timezone.utc).isoformat(timespec="seconds"), "job": job, "where": where, "seconds": round(seconds, 1),
        "cpu_seconds": round(cpu_seconds, 2), "memory_mb": round(memory_bytes / MB, 1), "exit": exit_code,
    }, sort_keys=True) + "\n"


def append(text: str, log: Path) -> None:
    """Add a whole line in one write, so that two jobs ending together can't mix theirs.

    Never creates the file: made by a job that runs as root, it would shut out all the others.
    """
    fd = os.open(log, os.O_WRONLY | os.O_APPEND)
    try:
        os.write(fd, text.encode())
    finally:
        os.close(fd)


def used() -> tuple[float, float]:
    """Processor seconds, and the most memory held at once by this process or one it started and waited for."""
    own, started = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    unit = 1 if sys.platform == "darwin" else 1024  # macOS counts bytes, Linux KB
    return (own.ru_utime + own.ru_stime + started.ru_utime + started.ru_stime,
            max(own.ru_maxrss, started.ru_maxrss) * unit)


def measured(job: str, main: Callable[[], int | None], log: Path | None = None) -> int:
    """Run `main` and write its line. Returns its exit code, or lets its exception through."""
    log = LOG if log is None else log
    began = time.monotonic()
    code = 1
    try:
        code = main() or 0
        return code
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else int(exc.code is not None)
        raise
    finally:
        try:
            cpu, memory = used()
            append(line(job, "mac", datetime.now(timezone.utc), time.monotonic() - began, cpu, memory, code), log)
        except PermissionError:
            # Only the platform's accounts may write the log, so this is usually a test that a person started.
            print("this run was not measured, as this account can't write the jobs log. If you ran it by hand, that's fine: "
                  "nothing else is affected", file=sys.stderr)
        except (OSError, ValueError) as exc:
            print(f"this run was not measured: {type(exc).__name__}", file=sys.stderr)
