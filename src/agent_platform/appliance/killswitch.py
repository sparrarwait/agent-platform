"""The kill switch (decision B7): one command makes the appliance refuse everything.

    python -m agent_platform.appliance.killswitch on     # stop all agent traffic
    python -m agent_platform.appliance.killswitch off
    python -m agent_platform.appliance.killswitch status

It writes OPA's `killswitch` data file, which OPA reloads as soon as it changes (`--watch`).
The policy treats a missing or unreadable file as engaged, so deleting it also stops traffic.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

DEFAULT = Path("/Users/platform/appliance/state/killswitch/data.json")


def set_state(path: Path, engaged: bool) -> None:
    """Write atomically, so OPA never reads a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".killswitch-")
    with os.fdopen(fd, "w") as fh:
        json.dump({"engaged": engaged}, fh)  # OPA maps killswitch/data.json to data.killswitch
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
