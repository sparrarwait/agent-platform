"""One investment run, and a journal entry for every run (decision B131, under B39).

    python -m agent_platform.investment.run --venue demo --journal PATH
    python -m agent_platform.investment.run --venue paper --journal PATH --paper-state PATH

The run is a scheduled batch job (A1), not a daemon. Its steps, in order:

    kill switch -> recover open intents -> reconcile -> decide -> exits -> entries -> journal

Market data, the screen, the agent veto, sizing and the pre-trade gate slot in between
reconcile and execute in M1 to M3. M0 runs `NullStrategy`, so a run that gets that far
places nothing.

Whatever happens, the run ends by appending one `investment.run` event: what ran, against
which venue, the steps it finished, the orders it placed, and `ok` or `halted` with the
reason. A halt is not a failure of the platform: doing nothing is always safe (A3, A6).
Exit code 0 means ok, 2 means halted.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from agent_platform.appliance import killswitch
from agent_platform.journal import Journal

from .orderguard import EXECUTION, HaltError, OrderGuard
from .reconcile import reconcile
from .strategy import NullStrategy, Strategy
from .venue import Side, Venue, VenueError

RUN = "investment.run"
DEFAULT_SECRET = Path("/Users/platform/agents/execution/secrets/t212.json")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def run_once(
    journal: Journal,
    venue: Venue,
    *,
    strategy: Strategy | None = None,
    book: str | None = None,
    killswitch_engaged: Callable[[], bool] = lambda: False,
    actor: str = EXECUTION,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Run once and journal it. Returns the journalled payload."""
    strategy = strategy or NullStrategy()
    record: dict[str, Any] = {
        "run_id": run_id or uuid.uuid4().hex,
        "book": book or venue.environment,
        "venue": venue.environment,
        "strategy": strategy.name,
        "started_at": _now(),
        "steps": [],
        "orders": [],
        "outcome": "ok",
        "reason": None,
    }
    steps: list[str] = record["steps"]
    try:
        if killswitch_engaged():
            raise HaltError("the kill switch is engaged")
        steps.append("killswitch")

        guard = OrderGuard(journal, venue, actor=actor)
        record["recovered"] = guard.recover()
        steps.append("recover")

        rec = reconcile(journal, venue, guard, run_id=record["run_id"], book=record["book"], actor=actor)
        record["reconciliation_seq"] = rec.seq
        steps.append("reconcile")

        caps = venue.capabilities()
        orders = strategy.decide(rec.account, caps)
        if refused := getattr(strategy, "refused", None):  # by the pre-trade check (B191)
            record["refused"] = refused
        steps.append("decide")

        # Exits before entries (A5): a run that dies partway has already protected positions.
        for phase, side in (("exits", Side.SELL), ("entries", Side.BUY)):
            for request in [o for o in orders if o.side is side]:
                placed = guard.submit(record["run_id"], request)
                record["orders"].append({
                    "symbol": request.symbol, "side": request.side.value,
                    "quantity": format(request.quantity, "f"),
                    "venue_order_id": placed.venue_order_id if placed else None,
                    "result": "placed" if placed else "rejected",
                })
            steps.append(phase)
    except (HaltError, VenueError) as exc:
        record["outcome"], record["reason"] = "halted", f"{type(exc).__name__}: {exc}"[:1000]
    except Exception as exc:  # noqa: BLE001 - anything unexpected halts too, and is journalled
        record["outcome"], record["reason"] = "halted", f"unexpected {type(exc).__name__}: {exc}"[:1000]
    finally:
        record["finished_at"] = _now()
        journal.append(actor, RUN, record)
    return record


def _no_prices(symbol: str) -> Decimal:
    raise VenueError(f"no market data for {symbol} until M1")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.investment.run")
    parser.add_argument("--venue", choices=["demo", "paper"], required=True)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--secret", type=Path, default=DEFAULT_SECRET, help="Trading 212 demo key file")
    parser.add_argument("--paper-state", type=Path, help="paper portfolio file (paper only)")
    parser.add_argument("--killswitch-file", type=Path, default=killswitch.DEFAULT)
    args = parser.parse_args(argv)

    def engaged() -> bool:
        return killswitch.is_engaged(args.killswitch_file)

    with Journal(args.journal) as journal:
        venue: Venue
        try:
            if args.venue == "demo":
                from .trading212 import Trading212Demo  # noqa: PLC0415

                venue = Trading212Demo.from_secret_file(args.secret)  # places nothing until M2 (B162)
            else:
                if args.paper_state is None:
                    parser.error("--paper-state is required for --venue paper")
                from .simulated import PaperVenue  # noqa: PLC0415

                venue = PaperVenue(args.paper_state, prices=_no_prices)
        except VenueError as exc:
            journal.append(EXECUTION, RUN, {"venue": args.venue, "outcome": "halted",
                                            "reason": str(exc), "steps": [], "orders": []})
            print(f"HALTED  {exc}", file=sys.stderr)
            return 2
        try:
            record = run_once(journal, venue, killswitch_engaged=engaged)
        finally:
            close = getattr(venue, "close", None)
            if close:
                close()
    if record["outcome"] == "ok":
        print(f"OK  run {record['run_id']}: {', '.join(record['steps'])}")
        return 0
    print(f"HALTED  run {record['run_id']}: {record['reason']}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
