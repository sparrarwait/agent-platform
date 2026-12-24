"""The kill switch (decision B7): one command makes the appliance refuse everything.

    python -m agent_platform.appliance.killswitch on     # stop all agent traffic
    python -m agent_platform.appliance.killswitch off
    python -m agent_platform.appliance.killswitch status

It writes a small state file. OPA asks for its content on every request, through a reader in
the appliance (mac/appliance/killswitch/serve.py, B151), so a new request is refused at once.
Envoy asks the same reader every second and closes the tunnels already open (B242). A missing or
unreadable file, or a reader that doesn't answer, counts as engaged.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

DEFAULT = Path("/Users/platform/appliance/state/killswitch/data.json")


def set_state(path: Path, engaged: bool, by: str | None = None) -> None:
    """Write atomically, so nothing reads a half-written file. `by` names an agent that engaged it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".killswitch-")
    with os.fdopen(fd, "w") as fh:
        os.fchmod(fh.fileno(), 0o644)  # the reader runs as another user inside the VM
        json.dump({"engaged": engaged, **({"by": by} if by else {})}, fh)
    os.replace(tmp, path)


def is_engaged(path: Path) -> bool:
    """Mirror of the policy's rule: anything but an explicit false is engaged."""
    try:
        return json.loads(path.read_text())["engaged"] is not False
    except (OSError, ValueError, KeyError, TypeError):
        return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.appliance.killswitch")
    parser.add_argument("action", choices=["on", "off", "status"])
    parser.add_argument("--file", type=Path, default=DEFAULT)
    args = parser.parse_args(argv)
    if args.action != "status":
        set_state(args.file, engaged=args.action == "on")
    print("ENGAGED: all agent traffic is refused" if is_engaged(args.file) else "off: policy applies")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
