"""Reconcile or halt (carried A2 and A3, decision B130).

The broker is the source of truth and local state is a cache. Every run starts here, and
either the venue agrees with what the journal says should be there, or the run halts and
trades nothing. There is no best-effort merging.

Local state is the last clean reconciliation in the journal plus the fills of the orders
the OrderGuard recorded since. The run halts when:

- an order intent is still unresolved (C1);
- the venue has an open order the OrderGuard never recorded;
- an order the OrderGuard recorded can't be found at the venue;
- any position differs from what is expected, by any amount (Decimal, A8);
- the account currency changed;
- cash is lower than expected by more than the tolerance. Withdrawals are impossible (X7)
  and nothing else should take money out, so a fall is a problem. A rise (a deposit,
  dividend or interest) is adopted from the broker and journalled.

The first reconciliation of a book has nothing to compare with, so it adopts the broker's
state as the baseline (A2). The milestone's exit test is seven clean reconciliations in a
row against Trading 212 demo: `clean_streak()` counts them from the journal.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from agent_platform.journal import Event, Journal

from .orderguard import CLOCK_SKEW, EXECUTION, HaltError, OrderGuard
from .venue import AccountState, Side, Venue, VenueOrder

CLEAN, HALTED = "reconcile.clean", "reconcile.halted"
MIN_CASH_TOLERANCE = Decimal("0.05")  # pennies of rounding and fees
TRADED_CASH_TOLERANCE = Decimal("0.01")  # plus 1% of traded value (stamp duty, FX fees)


@dataclass(frozen=True)
class Reconciliation:
    seq: int
    account: AccountState
    baseline: bool
    cash_unexplained_in: Decimal


def _last_clean(journal: Journal, book: str) -> Event | None:
    last = None
    for event in journal.events(kind=CLEAN):
        if event.payload.get("book") == book:
            last = event
    return last


def _money(d: Decimal) -> str:
    return format(d, "f")


def reconcile(journal: Journal, venue: Venue, guard: OrderGuard, *, run_id: str,
              book: str | None = None, actor: str = EXECUTION) -> Reconciliation:
    book = book or venue.environment
    reasons: list[str] = []

    pending = guard.unresolved()
    if pending:
        reasons.append(f"{len(pending)} order intent(s) unresolved")

    account = venue.account()
    open_orders = {o.venue_order_id: o for o in venue.open_orders()}
    known = guard.known_venue_order_ids()
    for oid, order in open_orders.items():
        if oid not in known:
            reasons.append(f"open order {oid} ({order.side} {order.quantity} {order.symbol}) "
                           "was not placed through the OrderGuard")

    baseline = _last_clean(journal, book)
    cash_in = Decimal(0)
    if baseline is not None and not reasons:
        fills = _fills_since(venue, guard, baseline, open_orders)
        reasons, cash_in = _compare(baseline, account, fills)

    if reasons:
        journal.append(actor, HALTED, {"run_id": run_id, "book": book, "venue": venue.environment,
                                       "reasons": reasons})
        raise HaltError("reconciliation failed: " + "; ".join(reasons))

    ours_open = {oid: {"filled_quantity": _money(o.filled_quantity), "filled_value": _money(o.filled_value),
                       "symbol": o.symbol, "side": o.side.value}
                 for oid, o in open_orders.items()}
    event = journal.append(actor, CLEAN, {
        "run_id": run_id, "book": book, "venue": venue.environment,
        "currency": account.currency, "cash": _money(account.cash),
        "positions": {s: _money(q) for s, q in account.positions.items()},
        "open_orders": ours_open,
        "baseline": baseline is None,
        "cash_unexplained_in": _money(cash_in),
    })
    return Reconciliation(event.seq, account, baseline is None, cash_in)


def _fills_since(venue: Venue, guard: OrderGuard, baseline: Event,
                 open_orders: dict[str, VenueOrder]) -> tuple[dict[str, Decimal], Decimal, Decimal, list[str]]:
    """Signed quantity change per symbol, signed cash change and traded value since `baseline`."""
    at_baseline = baseline.payload.get("open_orders", {})
    ours = guard.venue_order_ids_after(baseline.seq) | set(at_baseline)
    if not ours:
        return {}, Decimal(0), Decimal(0), []
    since = datetime.fromisoformat(baseline.at) - CLOCK_SKEW
    seen = {o.venue_order_id: o for o in venue.order_history(since)}
    seen.update(open_orders)
    qty: dict[str, Decimal] = defaultdict(Decimal)
    cash = traded = Decimal(0)
    problems = []
    for oid in sorted(ours):
        order = seen.get(oid)
        if order is None:
            problems.append(f"order {oid} is in the journal but not at the venue")
            continue
        before = at_baseline.get(oid, {})
        dq = order.filled_quantity - Decimal(before.get("filled_quantity", "0"))
        dv = order.filled_value - Decimal(before.get("filled_value", "0"))
        sign = 1 if order.side is Side.BUY else -1
        qty[order.symbol] += sign * dq
        cash -= sign * dv
        traded += abs(dv)
    return dict(qty), cash, traded, problems


def _compare(baseline: Event, account: AccountState,
             fills: tuple[dict[str, Decimal], Decimal, Decimal, list[str]]) -> tuple[list[str], Decimal]:
    """Reasons to halt, and any cash that arrived unexplained (adopted, not a halt)."""
    p = baseline.payload
    dq, cash_change, traded, reasons = fills
    if account.currency != p["currency"]:
        reasons.append(f"account currency changed from {p['currency']} to {account.currency}")
    expected: dict[str, Decimal] = defaultdict(Decimal, {s: Decimal(q) for s, q in p["positions"].items()})
    for symbol, change in dq.items():
        expected[symbol] += change
    expected_clean = {s: q for s, q in expected.items() if q != 0}
    for symbol in sorted(set(expected_clean) | set(account.positions)):
        want, have = expected_clean.get(symbol, Decimal(0)), account.positions.get(symbol, Decimal(0))
        if want != have:
            reasons.append(f"{symbol}: expected {_money(want)}, venue holds {_money(have)}")
    expected_cash = Decimal(p["cash"]) + cash_change
    tolerance = max(MIN_CASH_TOLERANCE, traded * TRADED_CASH_TOLERANCE)
    if account.cash < expected_cash - tolerance:
        reasons.append(f"cash is {_money(account.cash)}, expected at least {_money(expected_cash - tolerance)}: "
                       "money left the account with no order to explain it")
    extra = account.cash - expected_cash
    return reasons, (extra if extra > tolerance else Decimal(0))


def clean_streak(journal: Journal, book: str) -> int:
    """How many reconciliations in a row, most recent first, were clean for `book`."""
    streak = 0
    for event in journal.events():
        if event.kind in (CLEAN, HALTED) and event.payload.get("book") == book:
            streak = streak + 1 if event.kind == CLEAN else 0
    return streak
