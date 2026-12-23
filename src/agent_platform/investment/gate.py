"""The pre-trade check: the last look at every order before it goes anywhere (X4, decision B191).

The rules and the sizing propose; this decides. It shares no code or number with them on purpose,
so one mistake can't pass both: the limits are written out again here, and a test fails if a
sweep could ever ask for more than they allow. Everything is worked out again in `Decimal` from
the account and the prices.

Any order it doesn't like is refused with a reason. One refused order also refuses every purchase
in the same run, because it means the sizing is wrong somewhere. Sales that pass still go ahead,
since they only ever lower the risk.

What it can't check: how much is in one sector, because the free prices don't say which sector a
share is in. The limit on shares that move alike (S1) stands in for it.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .venue import Side

MOST_IN_ONE_SHARE = Decimal("0.10")
MOST_INVESTED = Decimal("0.90")
MOST_LOST_AT_A_STOP = Decimal("0.01")
CLOSEST_STOP, FURTHEST_STOP = Decimal("0.10"), Decimal("0.15")  # below the price (B92)
MOST_PURCHASES = 2
CHEAPEST_SHARE = Decimal("1")
OLDEST_PRICE_DAYS = 5  # a long weekend, and one day late
ROUNDING = Decimal("0.01")  # a penny or a cent, never more
NEVER = frozenset({"NOW", "NOW_US_EQ"})  # ServiceNow: Chris works with it, so it is never traded


@dataclass(frozen=True)
class Proposal:
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal
    price_day: date
    stop: Decimal | None = None  # the selling price that limits the loss; purchases only


@dataclass(frozen=True)
class Verdict:
    passed: list[Proposal]
    refused: list[tuple[Proposal, str]]


def _number(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > 0


def _wrong(p: Proposal, today: date) -> str | None:
    """What is wrong with the order whatever the account holds."""
    if not _number(p.quantity) or not _number(p.price):
        return "the quantity or the price isn't a positive number"
    if not 0 <= (today - p.price_day).days <= OLDEST_PRICE_DAYS:
        return f"its price is from {p.price_day}, and today is {today}"
    return None


def check(proposals: Sequence[Proposal], *, cash: Decimal, holdings: Mapping[str, tuple[Decimal, Decimal]],
          allowed: Collection[str], today: date) -> Verdict:
    """`holdings` maps each share to its quantity and price. `allowed` is what may be bought."""
    passed: list[Proposal] = []
    refused: list[tuple[Proposal, str]] = []
    left = {s: q for s, (q, _) in holdings.items()}
    for p in (p for p in proposals if p.side is Side.SELL):
        reason = _wrong(p, today)
        if reason is None and p.quantity > left.get(p.symbol, Decimal(0)):
            reason = f"it would sell {p.quantity} and only {left.get(p.symbol, Decimal(0))} are held"
        if reason:
            refused.append((p, reason))
        else:
            left[p.symbol] -= p.quantity
            passed.append(p)

    # Purchases are judged against what is held now. Sales may not fill, so they free nothing.
    invested = sum((q * price for q, price in holdings.values()), Decimal(0))
    equity = cash + invested
    purchases: list[Proposal] = []
    for p in (p for p in proposals if p.side is not Side.SELL):
        reason = _wrong(p, today)
        if reason is None:
            cost = p.quantity * p.price
            if not cash.is_finite() or cash < 0 or not all(_number(q) and _number(x) for q, x in holdings.values()):
                reason = "the account's own figures don't make sense"
            elif p.symbol in NEVER:
                reason = "this share is never traded"
            elif p.symbol not in allowed:
                reason = "it isn't one of the shares that may be bought"
            elif p.symbol in holdings or any(p.symbol == other.symbol for other in purchases):
                reason = "it is already held or already being bought"
            elif len(purchases) == MOST_PURCHASES:
                reason = f"it is more than {MOST_PURCHASES} purchases in one run"
            elif p.price < CHEAPEST_SHARE:
                reason = f"it costs less than {CHEAPEST_SHARE}"
            elif cost > equity * MOST_IN_ONE_SHARE + ROUNDING:
                reason = "it is more than 10% of the account in one share"
            elif invested + cost > equity * MOST_INVESTED + ROUNDING:
                reason = "it would leave less than 10% in cash"
            elif cost > cash:
                reason = "there isn't enough cash"
            elif not _number(p.stop):
                reason = "it has no stop"
            elif not p.price * (1 - FURTHEST_STOP) <= p.stop <= p.price * (1 - CLOSEST_STOP):
                reason = "its stop isn't 10% to 15% below the price"
            elif p.quantity * (p.price - p.stop) > equity * MOST_LOST_AT_A_STOP + ROUNDING:
                reason = "it could lose more than 1% of the account at its stop"
        if reason:
            refused.append((p, reason))
        else:
            purchases.append(p)
            invested += cost
            cash -= cost
    if refused:
        refused += [(p, "another order in the same run was refused") for p in purchases]
        purchases = []
    return Verdict(passed + purchases, refused)


def stop_may_move(old: Decimal, new: Decimal) -> bool:
    """A stop only ever moves up (B92)."""
    return _number(old) and _number(new) and new >= old
