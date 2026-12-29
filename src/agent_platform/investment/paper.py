"""Paper portfolios: the rules carried forward day by day with pretend money (decision B190).

Each portfolio is one set of `Settings`. Once a day's US prices are in, `step` takes every
portfolio through that day exactly as `History.test` does in backtest.py: fill yesterday's orders
at the open, check the stops against the day's low, then decide what to do at the next open. A
test runs the two side by side and they must end with the same money. The difference is that
here tomorrow hasn't happened yet.

The journal is the only record. Each portfolio adds one `paper.day` event for each trading day,
holding everything the next day needs, so there is no second file to disagree with it. A day that
was missed is worked through later in order. A position is kept as its value and its stop as a
share of the last price, so a split or a dividend changes nothing.

Every order goes through the pre-trade check (gate.py, B191), as real ones will.

Nothing here contacts a broker. The orders are never `order.*` events and the book is never
`demo`, so they can't be taken for Trading 212's (B130, B160).

Once practice orders are switched on (B193), one more portfolio starts, the practice account's twin,
and this job writes the plan for the practice account from it. It still sends nothing.

    python -m agent_platform.investment.paper --config ... --folder ... --journal ... \\
        --registry ... --names ... --tax ... --killswitch ... --settings ... --textfile-dir ...
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable
from dataclasses import astuple, dataclass, fields
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from agent_platform import maintenance
from agent_platform import tax_check
from agent_platform.appliance import killswitch
from agent_platform.host import runs, textfile
from agent_platform.identity import registry
from agent_platform.journal import Journal
from agent_platform.reporting import check as database
from agent_platform.reporting import daily_prices, prices
from agent_platform.secrets import fetch

from . import gate, practice
from .backtest import COST, MAX_INVESTED, MAX_NEW, MAX_POSITION, YEAR, Day, History, Prices, Settings
from .venue import Side

ACTOR = "spiffe://platform/system/paper"
KIND = "paper.day"
START = 10_000.0  # pretend dollars. The rules work in shares of the account, so the amount changes nothing
FIRST_BOOK = "starting-rules"
BOOK = re.compile(r"starting-rules|variant-[1-9][0-9]{0,8}")
MOST_BOOKS = 20
WINDOW = YEAR + 100  # trading days kept before the first one worked through: the rules look back 252
ENOUGH = 0.95  # of the shares that traded the day before, before a day counts as arrived
ENDED_AFTER = 5  # trading days without a price

# A question counts once every shuffle is done, and passes on 95 of them (B137, B147).
PASSED = """SELECT a.question_id, s.variant_id, s.gate_days, s.regime, s.lookback, s.skip, s.momentum_weight,
       s.max_correlation, s.stop, s.trailing, s.risk, s.review_days
  FROM reporting.sweep_answers a JOIN reporting.sweep_settings s ON s.variant_id = a.best_variant
 WHERE a.status = 'answered' AND a.best_beats >= 95
 ORDER BY a.priority;"""


class PaperError(Exception):
    """The portfolios can't be carried forward safely, so nothing was recorded."""


@dataclass(frozen=True)
class Market:
    """The last year or so of prices, and which share is which."""

    history: History
    tickers: list[str]  # 0 is the market
    days: list[str]  # item 0 is unused, as in Prices
    closes: list[dict[int, float]]  # as traded, by day

    def share(self, ticker: str) -> int | None:
        return self.tickers.index(ticker) if ticker in self.tickers else None


def load(series: dict[str, list[dict]], since: str | None) -> Market:
    """`series` maps each ticker to its joined history. `since` is the last day already done."""
    calendar = [r["day"] for r in series[prices.MARKET]]
    done = sum(d <= since for d in calendar) if since else len(calendar) - 1
    calendar = calendar[max(0, done - WINDOW):]
    number = {d: i for i, d in enumerate(calendar, 1)}
    names = [prices.MARKET]
    held: list[list[dict]] = [[r for r in series[prices.MARKET] if r["day"] in number]]
    for ticker in sorted(set(series) - {prices.MARKET}):
        if rows := [r for r in series[ticker] if r["day"] in number]:
            names.append(ticker)
            held.append(rows)
    closes: list[dict[int, float]] = [{} for _ in range(len(calendar) + 1)]
    for share, rows in enumerate(held):
        for r in rows:
            closes[number[r["day"]]][share] = r["close"]
    p = Prices((Day(share, number[r["day"]], r["open"], r["low"], r["close"], r["volume"], r["adj_close"])
                for share, rows in enumerate(held) for r in rows), 1)
    history = History(p, 0)
    for share, last in enumerate(p.last):  # a share without a price today is worth what it was
        for day in range(last + 1, p.days + 1):
            history.close[share][day] = history.close[share][last]
    return Market(history, names, ["", *calendar], closes)


def arrived(m: Market, day: int, held: set[str]) -> bool:
    """Whether a day's prices are complete enough to act on. Late is not the same as gone."""
    before, now = set(m.closes[day - 1]), set(m.closes[day])
    if len(before & now) < ENOUGH * len(before):
        return False
    return all((s := m.share(t)) is None or s in now or ended(m, s, day) for t in held)


def ended(m: Market, share: int, day: int) -> bool:
    return m.history.prices.last[share] <= day - ENDED_AFTER


def opening(settings: Settings) -> dict[str, Any]:
    """A new portfolio, before its first day."""
    return {"settings": list(astuple(settings)), "cash": START, "positions": {}, "sells": [], "buys": [],
            "target": 0.0, "day_number": -1, "peak": START, "deepest": 0.0, "trades": 0, "refused": 0}


def step(state: dict[str, Any], m: Market, day: int,
         gone: Callable[[Market, int, int], bool] = ended) -> dict[str, Any]:
    """One portfolio, one trading day later."""
    s = Settings(*state["settings"])
    h, p = m.history, m.history.prices
    cash, stop = state["cash"], s.stop / 100
    held = {t: list(v) for t, v in state["positions"].items()}  # value and stop, against the last close
    events: list[dict[str, Any]] = []

    def sell(ticker: str, value: float, why: str) -> None:
        nonlocal cash
        cash += value * (1 - COST)
        del held[ticker]
        events.append({"share": ticker, "side": "SELL", "value": round(value, 2), "why": why})

    # From the last close to this one. A share with no price today stays where it was.
    opens: dict[str, float] = {}  # the open, against today's close
    lows: dict[str, float] = {}
    for ticker in set(held) | set(state["buys"]):
        share = m.share(ticker)
        trading = share is not None and p.last[share] >= day
        opens[ticker] = p.open[share][day] if trading else 1.0
        lows[ticker] = p.low[share][day] if trading else 1.0
        if ticker in held and trading:
            moved = h.close[share][day] / h.close[share][day - 1]
            held[ticker][0] *= moved
            held[ticker][1] /= moved

    for ticker in state["sells"]:
        if ticker in held:
            sell(ticker, held[ticker][0] * opens[ticker], "fell below its average")
    target = state["target"]
    for ticker in state["buys"]:
        share = m.share(ticker)
        if share is not None and p.last[share] >= day and target * (1 + COST) <= cash:
            held[ticker] = [target / opens[ticker], opens[ticker] * (1 - stop)]
            cash -= target * (1 + COST)
            events.append({"share": ticker, "side": "BUY", "value": round(target, 2), "why": "picked by the rules"})

    for ticker in list(held):
        value, limit = held[ticker]
        share = m.share(ticker)
        if lows[ticker] <= limit:
            sell(ticker, value * min(limit, opens[ticker]), "reached its stop")
        elif share is None or gone(m, share, day):
            sell(ticker, value, "stopped trading")
        elif s.trailing and 1 - stop > limit:
            held[ticker][1] = 1 - stop

    equity = cash + sum(value for value, _ in held.values())
    peak = max(state["peak"], equity)
    out = {
        "settings": state["settings"], "day": m.days[day], "cash": cash, "positions": held, "sells": [], "buys": [],
        "target": 0.0, "day_number": state["day_number"] + 1, "equity": equity, "peak": peak,
        "deepest": max(state["deepest"], 1 - equity / peak), "trades": state["trades"] + len(events),
        "market": state.get("market", 1.0) * (h.close[0][day] / h.close[0][day - 1] if state["day_number"] >= 0 else 1.0),
        "events": events, "refused": state["refused"], "refusals": [],
    }
    if out["day_number"] % s.review_days == 0:
        _decide(out, s, m, day)
    return out


def _decide(out: dict[str, Any], s: Settings, m: Market, day: int) -> None:
    """What to do at the next open, after the pre-trade check."""
    h, held, equity = m.history, out["positions"], out["equity"]
    numbers = {t: m.share(t) for t in held}
    sells = [t for t, n in numbers.items() if h.close[n][day] < h.average(n, day, s.gate_days)
             and h.prices.last[n] >= day]
    kept = [t for t in held if t not in sells]
    picks: list[str] = []
    target = equity * min(s.risk / 100 / s.stop, MAX_POSITION)
    if not s.regime or h.close[0][day] >= h.average(0, day, s.gate_days):
        invested = sum(held[t][0] for t in kept)
        room = 0
        while room < MAX_NEW and invested + (room + 1) * target <= MAX_INVESTED * equity:
            room += 1
        if room:
            picks = [m.tickers[n] for n in h.picks(s, day, [numbers[t] for t in kept], room)]

    today = date.fromisoformat(m.days[day])
    price = {t: Decimal(repr(m.closes[day].get(m.share(t), 0.0))) for t in [*held, *picks]}
    # A held share with no price today counts at its last value, one unit at a time.
    holdings = {t: (Decimal(repr(v[0])) / price[t], price[t]) if price[t] else (Decimal(1), Decimal(repr(v[0])))
                for t, v in held.items()}
    orders = [gate.Proposal(t, Side.SELL, *holdings[t], today) for t in sells]
    orders += [gate.Proposal(t, Side.BUY, Decimal(repr(target)) / price[t], price[t], today,
                             price[t] * (100 - s.stop) / 100) for t in picks if price[t]]
    # The check sees what is held after this review's sales, which fill at the open before any purchase.
    staying = {t: v for t, v in holdings.items() if t not in sells}
    freed = sum((q * x for t, (q, x) in holdings.items() if t in sells), Decimal(0))
    sales = gate.check([o for o in orders if o.side is Side.SELL], cash=Decimal(repr(out["cash"])),
                       holdings=holdings, allowed=m.tickers[1:], today=today)
    purchases = gate.check([o for o in orders if o.side is Side.BUY], cash=Decimal(repr(out["cash"])) + freed,
                           holdings=staying, allowed=m.tickers[1:], today=today)
    out["sells"] = [o.symbol for o in sales.passed]
    out["buys"] = [o.symbol for o in purchases.passed] if not sales.refused else []
    out["target"] = target if out["buys"] else 0.0
    out["refusals"] = [{"share": o.symbol, "side": o.side.value, "why": why}
                       for o, why in sales.refused + purchases.refused]
    out["refused"] += len(out["refusals"])


# --- the daily job -------------------------------------------------------------------------

def books(journal: Journal) -> dict[str, dict[str, Any]]:
    """Each portfolio as it last stood."""
    return {e.payload["book"]: e.payload for e in journal.events(kind=KIND) if e.actor == ACTOR}


def passed(answer: bytes) -> dict[str, Settings]:
    """The variants that beat luck, checked again on this side."""
    try:
        item = json.loads(answer)["items"][0]
        found = {}
        for row in item["resultSet"]["items"]:
            name = f"variant-{int(row['variant_id'])}"
            if not BOOK.fullmatch(name):
                raise ValueError(name)
            found[name] = Settings(*(int(row[f.name]) for f in fields(Settings)))
    except (ValueError, KeyError, TypeError, IndexError):
        raise PaperError("unexpected answer from the database about which rules passed") from None
    return found


def newest_closes(folder: Path, day: str, wanted: set[str]) -> dict[str, tuple[str, float]]:
    """Each share's last price as traded, up to `day`."""
    out = {}
    for ticker in wanted:
        if rows := [r for r in daily_prices.joined(folder, ticker) if r["day"] <= day]:
            out[ticker] = (rows[-1]["day"], rows[-1]["close"])
    return out


def ask_database(settings: Path) -> bytes:
    secret = fetch.fetch_secret(fetch.REPORTING_READER, fetch.load_settings(settings))
    return database.ask(*database.login(secret), PASSED)


def advance(journal: Journal, folder: Path, ask: Callable[[], bytes], now: datetime,
            twin: bool = False) -> tuple[str, dict[str, dict[str, Any]]]:
    """Work through every day that has arrived. Returns a line for the log and the portfolios."""
    current = books(journal)
    done = min((b["day"] for b in current.values()), default=None)  # they differ if the last run was cut short
    market_day = max((d.isoformat() for f in (folder / f"{prices.MARKET}.csv.gz", folder / "daily" / f"{prices.MARKET}.csv.gz")
                      if (d := daily_prices.newest_day(f))), default=None)
    if market_day is None:
        return "waiting for the first prices", current
    if done and market_day <= done:
        return f"nothing newer than {done}", current
    # Two years covers WINDOW with room to spare, and thirteen would take a gigabyte.
    oldest = (date.fromisoformat(done or market_day) - timedelta(days=730)).isoformat()
    series = {t: [r for r in daily_prices.joined(folder, t) if r["day"] >= oldest] for t in daily_prices.tickers(folder)}
    m = load({t: rows for t, rows in series.items() if rows}, done)
    first = next((n for n, d in enumerate(m.days) if done and d > done), len(m.days) - 1)
    if first <= YEAR:
        raise PaperError(f"only {first} trading days of prices, and the rules need more than {YEAR}")
    worked, note = 0, ""
    for day in range(first, len(m.days)):
        holding = {t for b in current.values() for t in [*b["positions"], *b["buys"]]}
        if not arrived(m, day, holding):
            note = f"; {m.days[day]} isn't complete yet"
            break
        # A new portfolio never starts in the past: its first purchases must still be to come.
        if day == len(m.days) - 1 and now >= practice.next_open(m.days[day]):
            note = "; too late in the day for a new portfolio, so any new one starts with the next day's prices"
        elif day == len(m.days) - 1:
            if FIRST_BOOK not in current:
                current[FIRST_BOOK] = opening(Settings())
            if twin and practice.TWIN not in current:  # the same rules, from today, so the two can be compared
                current[practice.TWIN] = opening(Settings())
            try:
                known = {tuple(b["settings"]) for b in current.values()}
                for name, settings in passed(ask()).items():
                    if name not in current and astuple(settings) not in known:
                        if len(current) >= MOST_BOOKS:
                            note += f"; no room for {name}, there are {MOST_BOOKS} portfolios"
                            break
                        current[name] = opening(settings)
                        known.add(astuple(settings))
            except (PaperError, database.CheckError, fetch.SecretError, OSError, ValueError) as exc:
                note += f"; couldn't ask which rules passed ({exc})"
        for name in [n for n, b in current.items() if b.get("day", "") < m.days[day]]:
            after = step(current[name], m, day)
            journal.append(ACTOR, KIND, {"book": name, **after})
            current[name] = {"book": name, **after}
        worked += 1
    last = max((b["day"] for b in current.values()), default="none so far")
    return f"{len(current)} portfolios, {worked} day(s) worked through, up to {last}{note}", current


def record(directory: Path, current: dict[str, dict[str, Any]]) -> None:
    if not current:
        return
    newest = max(b["day"] for b in current.values())
    gauges = [
        textfile.Gauge("platform_paper_last_day_timestamp_seconds", "The newest trading day the paper portfolios have done.",
                       datetime.fromisoformat(newest).replace(tzinfo=UTC).timestamp()),
        textfile.Gauge("platform_paper_refused_orders", "Orders the pre-trade check refused at the newest day.",
                       float(sum(len(b["refusals"]) for b in current.values()))),
    ]
    gauges += [textfile.Gauge("platform_paper_return", "Growth since the start, after costs.",
                              b["equity"] / START - 1, {"book": name}) for name, b in sorted(current.items())]
    gauges += [textfile.Gauge("platform_paper_market_return", "The market's growth over the same days.",
                              b["market"] - 1, {"book": name}) for name, b in sorted(current.items())]
    textfile.write(directory, "paper.prom", gauges)


def live(config: Path) -> bool:
    """The switch in config/paper-portfolios.yaml. Anything but a plain `true` is off."""
    data = json.loads(config.read_text())
    if set(data) != {"live"} or not isinstance(data["live"], bool):
        raise PaperError("config/paper-portfolios.yaml must hold `live: true` or `live: false` and nothing else")
    return data["live"]


def main(argv: list[str] | None = None, ask: Callable[[Path], bytes] = ask_database) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.investment.paper", description=__doc__.splitlines()[0])
    for name in ("config", "registry", "names", "tax", "folder", "journal", "killswitch", "settings", "textfile-dir"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--calendar", action="store_true", help="wait while the maintenance calendar says so (B306)")
    args = parser.parse_args(argv)
    at = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        if not live(args.config):
            print(f"{at} the paper portfolios are switched off")
            return 0  # and no metrics, so the alert stays quiet until they are switched on
        if killswitch.is_engaged(args.killswitch):
            print(f"{at} the kill switch is on; the missed days are worked through afterwards")
            return 0
        now = datetime.now(UTC)
        if why := maintenance.held(maintenance.CALENDAR if args.calendar else None, ("watchman", "database"), now):
            print(f"{at} HELD  {why}; the missed days are worked through afterwards")
            return 0
        gateway = registry.load(args.registry).broker_gateway
        with Journal(args.journal) as journal:
            line, current = advance(journal, args.folder, lambda: ask(args.settings), now, twin=gateway.orders_on)
            if gateway.orders_on:
                try:
                    twin = current.get(practice.TWIN)
                    line += "; " + practice.write_plan(
                        journal, twin, practice.check_names(json.loads(args.names.read_text())),
                        lambda wanted: newest_closes(args.folder, twin["day"], wanted),
                        lambda: daily_prices.pound(args.folder), now, tax_check.load(args.tax),
                        gateway.max_quantity)
                except (practice.PracticeError, prices.PriceError) as exc:
                    line += f"; NO PRACTICE PLAN: {exc}"
        record(args.textfile_dir, current)
    except (PaperError, prices.PriceError, OSError, ValueError, KeyError) as exc:
        print(f"{at} FAIL  {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"{at} PASS  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("paper", main))
