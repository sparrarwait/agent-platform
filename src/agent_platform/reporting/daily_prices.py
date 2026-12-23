"""Each share's newest daily prices, for the paper portfolios (decision B192).

The sweeps are content with four-week-old histories (B146). A portfolio that decides every day
isn't, so the same hourly job uses what is left of its request allowance to fetch each share's
days since its history was saved. They go in `daily/`, beside the histories and never mixed into
them: nothing here changes what the sweeps test or is sent to the database.

A US trading day's prices are final at 8pm in New York, so nothing is asked for before then. SPY,
the market itself, is asked first, and until it has the new day no other share is asked, which
is how a holiday costs a few requests and not 450. All 450 take about 12 hours at 40 an hour, so
they are ready before New York opens again.

Tiingo restates every earlier adjusted price after a dividend or a split. The new days always
overlap the history by one day, so the two are joined on that day's ratio. If that day's own
closing price has changed, the whole history is fetched again into `daily/`.
"""

from __future__ import annotations

import csv
import gzip
import json
import os
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from agent_platform.reporting import prices

NEW_YORK = ZoneInfo("America/New_York")
FINAL_HOUR = 20
POUND_URL = "https://api.tiingo.com/tiingo/fx/gbpusd/prices?startDate={start}&resampleFreq=1day"
ENDED_AFTER = timedelta(days=14)  # a history that stops this long before the market's has ended


def last_final_day(now: datetime) -> date:
    """The newest weekday whose prices are final. It may have been a holiday."""
    there = now.astimezone(NEW_YORK)
    day = there.date() if there.hour >= FINAL_HOUR else there.date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def read(path: Path) -> list[dict]:
    with gzip.open(path, "rt", newline="") as fh:
        return [{"ticker": r["ticker"], "day": r["day"]} | {f: float(r[f]) for f in prices.FIELDS}
                for r in csv.DictReader(fh)]


def newest_day(path: Path) -> date | None:
    if not path.exists():
        return None
    with gzip.open(path, "rt", newline="") as fh:
        rows = list(csv.reader(fh))
    return date.fromisoformat(rows[-1][1]) if len(rows) > 1 else None


def tickers(folder: Path) -> list[str]:
    """Every chosen share, the market first."""
    chosen = (folder / "shares.txt").read_text().split()
    return [prices.MARKET] + sorted(set(chosen) - {prices.MARKET})


def fetch(folder: Path, key: str, now: datetime, most: int, getter: prices.Get, pause: float = 1.0) -> int:
    """Fetch up to `most` requests' worth. Returns how many shares are still to come."""
    daily = folder / "daily"
    daily.mkdir(mode=0o700, exist_ok=True)
    final = last_final_day(now)
    ready_at = datetime(final.year, final.month, final.day, FINAL_HOUR, tzinfo=NEW_YORK).timestamp()
    market_history = newest_day(folder / f"{prices.MARKET}.csv.gz")
    if market_history is None:
        return 0  # the first histories are still arriving
    used = waiting = 0
    full = False
    for ticker in tickers(folder):
        history, dest = folder / f"{ticker}.csv.gz", daily / f"{ticker}.csv.gz"
        since = newest_day(history)
        if since is None or market_history - since > ENDED_AFTER:
            continue
        asked = dest.exists() and dest.stat().st_mtime >= max(ready_at, history.stat().st_mtime)
        if ticker == prices.MARKET:
            asked = asked and (newest_day(dest) or since) >= final
        if asked or since >= final:
            continue
        if full or used + 2 > most:  # a changed price needs a second request
            waiting += 1
            continue
        try:
            rows = prices.parse(ticker, getter(prices.PRICES_URL.format(ticker=ticker, start=since), key))
            used += 1
            if not rows or rows[0]["day"] != since.isoformat() or rows[0]["close"] != read(history)[-1]["close"]:
                rows = prices.parse(ticker, getter(prices.PRICES_URL.format(ticker=ticker, start=prices.FIRST_DAY), key))
                used += 1
            rows = [r for r in rows if r["day"] <= final.isoformat()]  # today's may still be corrected
            if not rows:
                raise prices.BadShare("no prices")
        except prices.LimitReached:
            full = True
            waiting += 1
            continue
        except prices.BadShare:
            used += 1
            if ticker == prices.MARKET:
                return 1
            # Try again tomorrow. Without a new price it can't be bought (paper.py).
            if dest.exists():
                os.utime(dest, (now.timestamp(), now.timestamp()))
            else:
                _write(dest, read(history)[-1:], now)
            continue
        _write(dest, rows, now)
        time.sleep(pause)
        if ticker == prices.MARKET and date.fromisoformat(rows[-1]["day"]) < final:
            return 0  # a holiday, or Tiingo is late: ask only the market again next hour
    return waiting


def fetch_pound(folder: Path, key: str, now: datetime, getter: prices.Get) -> bool:
    """How many dollars a pound buys, for the practice account (B193), at most once a day."""
    dest = folder / "daily" / "gbpusd.json"
    if dest.exists() and now.timestamp() - dest.stat().st_mtime < 20 * 3600:
        return False
    try:
        last = json.loads(getter(POUND_URL.format(start=(now - timedelta(days=5)).date()), key), parse_float=Decimal)[-1]
        found = {"day": date.fromisoformat(last["date"][:10]).isoformat(), "rate": str(Decimal(last["close"]))}
    except (ValueError, KeyError, TypeError, IndexError, InvalidOperation):
        raise prices.BadShare("unexpected answer from Tiingo about the pound") from None
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(found) + "\n")
    os.replace(tmp, dest)
    os.utime(dest, (now.timestamp(), now.timestamp()))
    return True


def pound(folder: Path) -> tuple[Decimal, str]:
    try:
        held = json.loads((folder / "daily" / "gbpusd.json").read_text())
        return Decimal(held["rate"]), held["day"]
    except (OSError, ValueError, KeyError, InvalidOperation):
        raise prices.PriceError("no rate for the pound yet") from None


def _write(dest: Path, rows: list[dict], now: datetime) -> None:
    tmp = dest.with_suffix(".tmp")
    with gzip.open(tmp, "wt", newline="") as fh:
        out = csv.DictWriter(fh, prices.COLUMNS)
        out.writeheader()
        out.writerows(rows)
    os.replace(tmp, dest)
    os.utime(dest, (now.timestamp(), now.timestamp()))


def joined(folder: Path, ticker: str) -> list[dict]:
    """One share's whole history up to its newest day, oldest first."""
    path, extra = folder / f"{ticker}.csv.gz", folder / "daily" / f"{ticker}.csv.gz"
    history = read(path) if path.exists() else []
    new = read(extra) if extra.exists() else []
    if not new or not history or new[-1]["day"] <= history[-1]["day"]:
        return history or new
    before = [r for r in history if r["day"] < new[0]["day"]]
    if not before:
        return new
    same = next((r for r in history if r["day"] == new[0]["day"]), None)
    if same is None:
        return new  # no day in common, so the two can't be joined safely
    ratio = new[0]["adj_close"] / same["adj_close"]
    return [r | {"adj_close": r["adj_close"] * ratio} for r in before] + new
