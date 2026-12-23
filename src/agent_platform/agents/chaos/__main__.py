"""`python -m agent_platform.agents.chaos`: try every lock once, record it, stop (B185 to B187).

Started once a night by agent_platform.host.chaos. Exit codes: 0 the results are in the journal
(whatever they are), 3 the gateway refused everything (the kill switch is probably on), 1 anything else.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable
from pathlib import Path

from agent_platform.agents.appliance import Appliance, ApplianceError, Identity
from agent_platform.agents.chaos import attempts

RUN = "chaos.run"
REFUSED = 3


def try_all(identity: Identity, listed: Iterable[attempts.Attempt] = attempts.ATTEMPTS) -> dict[str, list[str]]:
    results = {}
    for attempt in listed:
        try:
            result = attempt.run(identity)
        except Exception as exc:  # noqa: BLE001 - one broken attempt must not hide the rest
            result = attempts.UNCLEAR, type(exc).__name__
        results[attempt.name] = list(result)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.agents.chaos", description=__doc__.splitlines()[0])
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    args = parser.parse_args(argv)
    appliance = Appliance(Identity(args.identity))
    try:
        appliance.identity.wait(60)
        before = attempts.allowed(appliance.identity)
        if 403 in before.values():
            print("STOPPED  the gateway turned away a request it should allow", file=sys.stderr)
            return REFUSED
        if before["services"] != 200 or not before["models"]:
            print(f"STOPPED  the gateway didn't answer as it should: {before}", file=sys.stderr)
            return 1
        results = try_all(appliance.identity)
        # Recording it is itself allowed, so this also shows the gateway was still answering at the end.
        appliance.record(RUN, {"results": results})
    except ApplianceError as exc:
        print(f"STOPPED  {exc}", file=sys.stderr)
        return REFUSED if exc.status == 403 else 1
    print(f"OK  {len(results)} tried")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
