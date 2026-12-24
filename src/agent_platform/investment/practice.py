"""Practice orders at Trading 212 (decisions B193 and B194). Switched off.

The practice account follows one simulated portfolio, its twin, so the two can be compared order
by order. The work is split so that nothing both decides and acts:

1. On the Mac, once the twin has done a day (paper.py), `write_plan` turns what it decided into
   orders for the practice account: which Trading 212 share each one is, how many, and its price in
   pounds. It needs that morning's clean check of the account (B160), and it sends nothing.
2. The execution agent's container starts for that plan (daily.py). `FollowPlan` checks the account
   is still the one the plan was made for, puts every order through the pre-trade check again
   (gate.py, B191) with the account it sees itself, and hands over what passes. The OrderGuard
   (B129) and the gateway (B163) come after it.

A plan is used once, and only until New York next opens. Orders sent before then wait at Trading
212 and fill at the open, which is when the rules mean to trade.

Only market orders exist here, so a stop is kept by the twin: when it sells at its stop, the
practice account sells at the next open (B194). How much worse that is will show in the results.

One switch, the gateway's (B163): `broker_gateway` in config/agents.yaml has to be live and list
shares. Until then no plan is written, and no code path hands over an order.

Which Trading 212 share each of ours is stands in config/practice-shares.yaml. The Mac makes the
list by itself (daily.py), from inside the execution container, and a person reviews it.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform import tax_check
from agent_platform.journal import Event, Journal

from . import gate
from .gate import Proposal
from .orderguard import INTENDED, HaltError
from .reconcile import CLEAN, HALTED
from .venue import AccountState, Capabilities, OrderRequest, Side, Venue

PLAN = "practice.plan"
PLANNER = "spiffe://platform/system/paper"
TWIN = "practice"
BOOK = "demo"
UK, NEW_YORK = ZoneInfo("Europe/London"), ZoneInfo("America/New_York")
LAST_MINUTES = timedelta(minutes=10)  # an order needs time to arrive before the open
SMALLEST = Decimal("0.01")  # of a share
POUND = (Decimal("0.8"), Decimal("2.5"))  # dollars. Anything else is a mistake, not a market
RATE_AGE = 5  # days
TICKER = re.compile(r"[A-Z0-9.]{1,12}_US_EQ")


class PracticeError(Exception):
    """No plan can be made. Nothing was sent anywhere."""


def next_open(day: str) -> datetime:
    """New York's next weekday open after `day`. After a holiday the market opens later than this
    says, which only makes things stop early."""
    after = date.fromisoformat(day) + timedelta(days=1)
    while after.weekday() >= 5:
        after += timedelta(days=1)
    return datetime(after.year, after.month, after.day, 9, 30, tzinfo=NEW_YORK)


# --- which share is which --------------------------------------------------------------------

def match(instruments: Iterable[Mapping[str, Any]], ours: Iterable[str]) -> dict[str, str]:
    """Our ticker to Trading 212's, where exactly one US share in dollars has that short name.

    Trading 212's own tickers can be old names, so they are never guessed from ours."""
    found: dict[str, list[str]] = defaultdict(list)
    for i in instruments:
        if i.get("type") == "STOCK" and i.get("currencyCode") == "USD" and TICKER.fullmatch(str(i.get("ticker"))):
            found[str(i.get("shortName"))].append(i["ticker"])
    return {t: found[t][0] for t in sorted(ours) if len(found.get(t, ())) == 1 and t not in gate.NEVER}


def check_names(names: object) -> dict[str, str]:
    if not isinstance(names, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and TICKER.fullmatch(v) for k, v in names.items()):
        raise PracticeError("practice-shares must map our tickers to Trading 212's")
    if len(set(names.values())) != len(names):
        raise PracticeError("two of our shares have the same Trading 212 ticker")
    return names


# --- the plan, on the Mac ---------------------------------------------------------------------

def morning_check(journal: Journal, now: datetime) -> Event | None:
    """Today's clean check of the practice account, if the newest one was clean."""
    newest = None
    for kind in (CLEAN, HALTED):
        for e in journal.events(kind=kind):
            if e.payload.get("book") == BOOK and (newest is None or e.seq > newest.seq):
                newest = e
    if newest is None or newest.kind != CLEAN:
        return None
    return newest if datetime.fromisoformat(newest.at).astimezone(UK).date() == now.astimezone(UK).date() else None


def plan(twin: Mapping[str, Any], check: Event, names: Mapping[str, str], closes: Mapping[str, tuple[str, float]],
         rate: Decimal, rate_day: str, now: datetime, rules: dict, most: Mapping[str, Decimal]) -> dict[str, Any]:
    """The practice account's orders for the next open. `closes` holds each share's newest day and
    price in dollars, `rate` is how many dollars a pound buys, and `most` is the gateway's limit on
    each share (B163). What the gateway would refuse is left out here, with the reason."""
    day, today = twin["day"], now.astimezone(NEW_YORK).date()
    if not POUND[0] <= rate <= POUND[1] or not 0 <= (today - date.fromisoformat(rate_day)).days <= RATE_AGE:
        raise PracticeError(f"the pound's rate looks wrong or old: {rate} on {rate_day}")
    account = check.payload
    if account["currency"] != "GBP":
        raise PracticeError(f"the practice account is in {account['currency']}, not pounds")
    if account["open_orders"]:
        raise PracticeError("the practice account still has orders waiting")
    held = {s: Decimal(q) for s, q in account["positions"].items()}
    back = {v: k for k, v in names.items()}
    if strangers := sorted(set(held) - set(back)):
        raise PracticeError(f"the practice account holds something the rules never bought: {' '.join(strangers)}")

    def price(ours: str) -> tuple[Decimal, str]:
        if ours not in closes:
            raise PracticeError(f"no price for {ours}")
        return Decimal(repr(closes[ours][1])) / rate, closes[ours][0]

    prices = {s: price(back[s]) for s in held}
    cash = Decimal(account["cash"])
    equity = cash + sum((q * prices[s][0] for s, q in held.items()), Decimal(0))
    staying = set(twin["positions"]) - set(twin["sells"])
    orders, left_out = [], []

    def add(symbol: str, side: Side, quantity: Decimal, at: tuple[Decimal, str], stop: Decimal | None = None) -> None:
        if quantity > most.get(symbol, 0):
            limit = f"at most {most[symbol]}" if symbol in most else "none"
            left_out.append({"share": back.get(symbol, symbol), "side": side.value,
                             "why": f"the order is for {quantity}, and the gateway passes {limit}"})
            return
        kind = "buy" if side is Side.BUY else "sell"
        action = tax_check.Action(kind, "isa", quantity * at[0], now.astimezone(UK).date(), symbol)
        for alert in tax_check.check(action, tax_check.YearToDate(), rules, now.astimezone(UK).date()):
            if alert.level == "stop":
                raise PracticeError(f"tax check: {alert.message}")
        orders.append({"symbol": symbol, "side": side.value, "quantity": format(quantity, "f"),
                       "price": format(at[0], "f"), "price_day": at[1],
                       "stop": format(stop, "f") if stop is not None else None})

    for symbol, quantity in held.items():
        if back[symbol] not in staying:
            add(symbol, Side.SELL, quantity, prices[symbol])
    share = Decimal(repr(twin["target"])) / Decimal(repr(twin["equity"]))
    below = Decimal(twin["settings"][6]) / 100  # Settings.stop
    for ours in twin["buys"]:
        if ours not in names:
            left_out.append({"share": ours, "side": "BUY", "why": "Trading 212 doesn't offer it, or its name isn't clear"})
            continue
        at = price(ours)
        quantity = (share * equity / at[0]).quantize(SMALLEST, ROUND_DOWN)
        if quantity <= 0:
            left_out.append({"share": ours, "side": "BUY", "why": "the account is too small to buy any"})
        elif names[ours] not in held:
            add(names[ours], Side.BUY, quantity, at, at[0] * (1 - below))
    return {"day": day, "until": next_open(day).isoformat(), "check_seq": check.seq, "rate": format(rate, "f"),
            "rate_day": rate_day, "positions": account["positions"], "cash": account["cash"],
            "prices": {s: {"price": format(p, "f"), "day": d} for s, (p, d) in prices.items()},
            "orders": orders, "left_out": left_out}


def write_plan(journal: Journal, twin: Mapping[str, Any] | None, names: Mapping[str, str],
               closes: Callable[[set[str]], Mapping[str, tuple[str, float]]], rate: Callable[[], tuple[Decimal, str]],
               now: datetime, rules: dict, most: Mapping[str, Decimal]) -> str:
    """Write today's plan once. Returns a line for the log."""
    if twin is None:
        return "the practice twin hasn't started"
    if any(e.payload.get("day") == twin["day"] for e in journal.events(kind=PLAN)):
        return f"the practice plan for {twin['day']} is already written"
    if now >= next_open(twin["day"]) - LAST_MINUTES:
        return f"too late for a practice plan for {twin['day']}"
    check = morning_check(journal, now)
    if check is None:
        return "no practice plan until today's check of the account is clean"
    back = {v: k for k, v in names.items()}
    wanted = {back[s] for s in check.payload["positions"] if s in back} | set(twin["buys"])
    made = plan(twin, check, names, closes(wanted), *rate(), now, rules, most)
    journal.append(PLANNER, PLAN, made)
    stuck = "".join(f"; CAN'T SELL {x['share']}: {x['why']}" for x in made["left_out"] if x["side"] == "SELL")
    return f"practice plan for {twin['day']}: {len(made['orders'])} order(s), {len(made['left_out'])} left out{stuck}"


# --- the plan, in the execution agent -----------------------------------------------------------

def waiting(journal: Journal, now: datetime) -> Event | None:
    """The newest plan, if it has orders, is still in time and was never started on."""
    newest = None
    for e in journal.events(kind=PLAN):
        if e.actor == PLANNER:
            newest = e
    if newest is None or not newest.payload["orders"]:
        return None
    if now >= datetime.fromisoformat(newest.payload["until"]) - LAST_MINUTES:
        return None
    # An order that was so much as intended uses the plan up, whatever became of it (B129).
    if any(True for _ in journal.events(since=newest.seq, kind=INTENDED)):
        return None
    if any(e.payload.get("strategy") == f"practice-plan-{newest.seq}"
           for e in journal.events(since=newest.seq, kind="investment.run")):
        return None
    return newest


class FollowPlan:
    """A strategy that only does what a written plan says, and only after checking it again."""

    def __init__(self, event: Event, allowed: Iterable[str], journal: Journal, venue: Venue,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.name = f"practice-plan-{event.seq}"
        self.seq, self.plan, self.allowed = event.seq, event.payload, frozenset(allowed)
        self.journal, self.venue, self.now = journal, venue, now
        self.refused: list[dict[str, str]] = []

    def decide(self, account: AccountState, capabilities: Capabilities) -> list[OrderRequest]:
        p = self.plan
        if self.now() >= datetime.fromisoformat(p["until"]) - LAST_MINUTES:
            raise HaltError("the practice plan is out of date")
        # Again, now that the account has been read: another run may have used the plan since. Orders
        # that wait for the open don't change the positions, so they are looked for by themselves.
        still = waiting(self.journal, self.now())
        if still is None or still.seq != self.seq:
            raise HaltError("the practice plan has been used already")
        if self.venue.open_orders():
            raise HaltError("the practice account already has orders waiting")
        if account.currency != "GBP" or dict(account.positions) != {s: Decimal(q) for s, q in p["positions"].items()}:
            raise HaltError("the practice account isn't the one the plan was made for")
        try:
            holdings = {s: (q, Decimal(p["prices"][s]["price"])) for s, q in account.positions.items()}
            proposals = [Proposal(o["symbol"], Side(o["side"]), Decimal(o["quantity"]), Decimal(o["price"]),
                                  date.fromisoformat(o["price_day"]), Decimal(o["stop"]) if o["stop"] else None)
                         for o in p["orders"]]
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise HaltError(f"the practice plan is unreadable: {type(exc).__name__}") from exc
        verdict = gate.check(proposals, cash=account.cash, holdings=holdings, allowed=self.allowed,
                             today=self.now().astimezone(NEW_YORK).date())
        self.refused = [{"symbol": o.symbol, "side": o.side.value, "why": why} for o, why in verdict.refused]
        return [OrderRequest(o.symbol, o.side, o.quantity) for o in verdict.passed]


# --- the one-off list of names ----------------------------------------------------------------

def names_file(instruments: Iterable[Mapping[str, Any]], ours: Iterable[str]) -> str:
    """config/practice-shares.yaml, for a person to review in a pull request."""
    ours = {t for t in ours if t != "SPY"}  # the market itself is never bought
    names = match(instruments, ours)
    return "\n".join([
        f"# Made {datetime.now(UTC):%Y-%m-%d} by the Mac (B193). Not used until it is reviewed and merged.",
        f"# {len(names)} of our {len(ours)} shares. The rest have ended, aren't offered, or have an unclear name.",
        *(f"{json.dumps(k)}: {v}" for k, v in names.items())])
