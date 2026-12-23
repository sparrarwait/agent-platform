"""`python -m agent_platform.agents.execution`: one investment run against Trading 212 demo, then stop (B131, B160).

Started once a day by agent_platform.investment.daily. It places orders only with `--orders`, which
the hourly practice order job alone passes (B193). Exit codes: 0 ok, 2 halted and
journalled, 3 the gateway refused it (the kill switch is probably on), 1 anything else.

With `--names` it reads our tickers from standard input and prints which Trading 212 share each one
is (B193). That run looks at the public list only, never the account, and writes nothing.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from agent_platform.agents import tunnel
from agent_platform.agents.appliance import Appliance, ApplianceError, Identity, broker_request
from agent_platform.agents.journal import RemoteJournal
from agent_platform.identity import registry
from agent_platform.investment import practice
from agent_platform.investment.orderguard import EXECUTION
from agent_platform.investment.run import RUN, run_once
from agent_platform.investment.trading212 import HOST, Trading212Demo
from agent_platform.investment.venue import VenueError

REFUSED = 3


def demo_transport(identity: Identity):
    """Trading 212's adapter, sent through the gateway. The demo host only (B128)."""
    host = HOST.removeprefix("https://")

    def send(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
        if not url.startswith(HOST + "/"):
            raise VenueError(f"refusing a request outside {HOST}")
        try:
            return tunnel.request(identity, host, method, url[len(HOST):], headers, body)
        except ApplianceError as exc:  # the tunnel never opened, so Trading 212 saw nothing
            raise VenueError(str(exc)) from exc

    return send


def gateway_transport(identity: Identity):
    """The same, but the gateway reads the request and adds the key (B163)."""
    def send(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
        if not url.startswith(HOST + "/"):
            raise VenueError(f"refusing a request outside {HOST}")
        try:
            return broker_request(identity, method, url[len(HOST):], headers, body)
        except ApplianceError as exc:  # no certificate, so nothing was sent
            raise VenueError(str(exc)) from exc

    return send


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.agents.execution", description=__doc__.splitlines()[0])
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    parser.add_argument("--secret", type=Path, default=Path("/secrets/t212.json"))
    parser.add_argument("--registry", type=Path, default=Path("/agent/config/agents.json"))
    parser.add_argument("--orders", action="store_true", help="place the practice plan that is waiting")
    parser.add_argument("--names", action="store_true", help="match our tickers to Trading 212's and stop")
    args = parser.parse_args(argv)
    listed = registry.load(args.registry)
    gateway = listed.broker_gateway.live
    appliance = Appliance(Identity(args.identity))
    journal = RemoteJournal(appliance, EXECUTION)

    def engaged() -> bool:
        # While the kill switch is on the gateway refuses everything, so an answer proves it is
        # off. A refusal stops the run here, before Trading 212 is asked anything.
        appliance.events(RUN, datetime.now(UTC), 1)
        return False

    try:
        appliance.identity.wait(60)
        engaged()
        if args.names:
            if gateway:
                print("FAILED  the key is in the gateway now, which doesn't pass this list on", file=sys.stderr)
                return 1
            venue = Trading212Demo.from_secret_file(args.secret, transport=demo_transport(appliance.identity))
            print(practice.names_file(venue.instruments(), sys.stdin.read().split()))
            return 0
        # Orders only when asked, for a written plan, through the gateway, and once switched on (B193).
        waiting = practice.waiting(journal, datetime.now(UTC)) if args.orders and listed.broker_gateway.orders_on else None
        try:
            if gateway:
                venue = Trading212Demo.through_gateway(gateway_transport(appliance.identity),
                                                       orders_enabled=waiting is not None)
            else:
                venue = Trading212Demo.from_secret_file(args.secret, transport=demo_transport(appliance.identity))
        except VenueError as exc:
            journal.append(EXECUTION, RUN, {"venue": "demo", "outcome": "halted", "reason": str(exc),
                                            "steps": [], "orders": []})
            print(f"HALTED  {exc}", file=sys.stderr)
            return 2
        strategy = practice.FollowPlan(waiting, listed.broker_gateway.max_quantity, journal, venue) if waiting else None
        record = run_once(journal, venue, strategy=strategy, killswitch_engaged=engaged)
    except VenueError as exc:  # only from --names: run_once journals its own
        print(f"FAILED  {exc}", file=sys.stderr)
        return 1
    except ApplianceError as exc:
        print(f"FAILED  {exc}", file=sys.stderr)
        return REFUSED if exc.status == 403 else 1
    if record["outcome"] != "ok":
        print(f"HALTED  run {record['run_id']}: {record['reason']}", file=sys.stderr)
        return 2
    print(f"OK  run {record['run_id']}: {', '.join(record['steps'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
