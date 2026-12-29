"""The Mac's side of an agent that runs once and stops (B160): start its container, then look in the
journal for what it wrote. The journal is believed, not the exit code.

Exit code 1 means "look again in an hour", which launchd does (the agent's .plist.j2).
"""

from __future__ import annotations

import argparse
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from agent_platform.appliance import killswitch
from agent_platform.identity import registry
from agent_platform.journal import Event, Journal

Check = Callable[[Journal, Callable[[], bool], Callable[[], int]], tuple[int, str]]


def written(journal: Journal, kind: str, actor: str, since: datetime) -> Event | None:
    """The newest event of this kind that this agent wrote, since its run was last due."""
    found = [e for e in journal.events(kind=kind) if e.actor == actor and datetime.fromisoformat(e.at) >= since]
    return found[-1] if found else None


def outcome(start: Callable[[], int]) -> str:
    """Run the container, and say how it ended."""
    try:
        return f"exit code {start()}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return type(exc).__name__


def check(this_run: Callable[[], Event | None], engaged: Callable[[], bool], start: Callable[[], int],
          summary: Callable[[Event], str], already: str, nothing: str) -> tuple[int, str]:
    """Run the agent if its run is due. Returns the exit code and a line for the log."""
    if this_run():
        return 0, already
    if engaged():
        return 1, "the kill switch is on, so nothing was started"
    code = outcome(start)
    if event := this_run():
        return 0, summary(event)
    return 1, f"FAILED  {nothing} ({code})"


def main(argv: list[str] | None, name: str, prog: str, description: str, check_run: Check,
         start_container: Callable[..., int], timeout: int) -> int:
    parser = argparse.ArgumentParser(prog=prog, description=description)
    for option in ("registry", "journal", "killswitch", "agents-dir"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--docker-compose", default="docker-compose")
    args = parser.parse_args(argv)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    if registry.load(args.registry).get(name) is None:
        print(f"{stamp} {name} is switched off, so nothing was read", flush=True)
        return 0
    with Journal(args.journal) as journal:
        code, line = check_run(journal, lambda: killswitch.is_engaged(args.killswitch),
                               lambda: start_container(args.docker_compose, args.agents_dir, name, timeout))
    print(f"{stamp} {line}", flush=True)
    return code
