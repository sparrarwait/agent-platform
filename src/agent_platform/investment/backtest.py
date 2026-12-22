"""The mechanical rules, tested on past prices (decisions B135 and B147).

This is the reference version. infra/oci/reporting/sweeps.sql holds the same rules in the
same order for the database, which runs the large sweeps; it must give the same answers as
this file on a made-up sample before each batch of work (`answers`). Change both together.

The rules, for one set of `Settings`, using daily prices adjusted for splits and dividends:

- Every `review_days` trading days, after the close: sell what has fallen below its
  `gate_days` average, and pick at most two shares to buy at the next open (S9, S10).
- A share can be picked if it has a year of history, costs at least $1, trades at least
  $1.25m a day and is above its average (S1, S2). With `regime` on, nothing is bought while
  the market is below its own average.
- Those are ranked on momentum and smoothness (S3, S4). From the top 20, a share too like one
  already held is passed over.
- Each position risks the same share of the account against its stop, with at most 10% in one
  share and 90% invested. The stop is checked against each day's low and never moves down (B92).
- Every trade pays `COST`, for currency conversion and the gap between buying and selling prices.

`shuffled` histories are for the luck check (B137): the market's months are put in another
order and shares swap months with each other, so nothing about the past predicts the future.
"""

from __future__ import annotations

import json
import math
from array import array
from collections.abc import Iterable, Iterator
from dataclasses import astuple, dataclass

COST = 0.0025  # each way: 0.15% currency conversion at Trading 212, 0.1% for the spread
YEAR, MONTH = 252, 21  # trading days
MIN_PRICE, MIN_TRADED, TRADED_DAYS = 1.0, 1_250_000.0, 63
MAX_POSITION, MAX_INVESTED, MAX_NEW, SHORTLIST = 0.10, 0.90, 2, 20

# What a sweep may vary, and how far (B138, B139). The database refuses anything else too.
RANGES = {
    "gate_days": (50, 250),
    "regime": (0, 1),
    "lookback": (63, 252),
    "skip": (0, 42),
    "momentum_weight": (0, 100),  # percent; smoothness has the rest
    "max_correlation": (30, 100),  # percent
    "stop": (10, 15),  # percent below the entry price
    "trailing": (0, 1),  # 1 moves the stop up behind the price
    "risk": (50, 100),  # hundredths of a percent of the account lost if a stop is hit
    "review_days": (5, 63),
}


@dataclass(frozen=True)
class Settings:
    """The defaults are the starting rules from the investment reference."""

    gate_days: int = 200
    regime: int = 1
    lookback: int = 252
    skip: int = 21
    momentum_weight: int = 60
    max_correlation: int = 80
    stop: int = 12
    trailing: int = 1
    risk: int = 100
    review_days: int = 21

    def __post_init__(self) -> None:
        for (name, (low, high)), value in zip(RANGES.items(), astuple(self), strict=True):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} must be a whole number from {low} to {high}, not {value!r}")


@dataclass(frozen=True)
class Result:
    score: float  # average daily return over its spread, for a year (the Sharpe ratio, no interest)
    annual_return: float
    max_drawdown: float
    trades: int


@dataclass(frozen=True)
class Day:
    share: int  # 0 is the market
    day: int  # from 1; the market has every day
    open: float
    low: float
    close: float
    volume: float
    adj_close: float


class Random:
    """The same simple random numbers in Python and in the database."""

    def __init__(self, seed: int) -> None:
        self.x = seed * 1_000_003 % 2_147_483_647
        for _ in range(5):
            self.below(2)

    def below(self, n: int) -> int:
        self.x = self.x * 48271 % 2_147_483_647
        return self.x % n

    def shuffle(self, items: list[int]) -> None:
        for i in range(len(items) - 1, 0, -1):
            j = self.below(i + 1)
            items[i], items[j] = items[j], items[i]


class Prices:
    """Every share's history on the market's calendar. Lists start at day 1; item 0 is unused."""

    def __init__(self, rows: Iterable[Day], start: int) -> None:
        """`rows` in order of share, then day. Trading starts on day `start`."""
        self.start = start
        self.first: list[int] = []
        self.last: list[int] = []
        self.first_close: list[float] = []
        self.excess: list[array] = []  # the day's move, over the market's
        self.open: list[array] = []  # over the close
        self.low: list[array] = []  # over the close
        self.fit: list[bytearray] = []  # may be picked at that day's close
        self.days = 0
        share = -1
        for r in rows:
            if r.share != share:
                share = r.share
                if share == 1:
                    self.days = self.last[0]
                    self.market = list(self._ratio)
                self.first.append(r.day)
                self.last.append(r.day)
                self.first_close.append(r.adj_close)
                size = (self.days or 20_000) + 1
                self._ratio = array("d", bytes(8 * size)) if share else [0.0]
                opens, lows = array("d", bytes(8 * size)), array("d", bytes(8 * size))
                traded = array("d", bytes(8 * size))
                fit = bytearray(size)
                self.excess.append(self._ratio if share else array("d"))
                self.open.append(opens)
                self.low.append(lows)
                self.fit.append(fit)
                close, recent = r.adj_close, 0.0
            if share == 0:
                self._ratio.append(r.adj_close / close)
                close = r.adj_close
                self.last[0] = r.day
                continue
            # A day without a price is a day when nothing moved and nothing traded.
            for day in range(self.last[-1] + 1, r.day + 1):
                missing = day < r.day
                price = close if missing else r.adj_close
                self._ratio[day] = price / close / self.market[day]
                close = price
                opens[day] = lows[day] = 1.0
                if day > TRADED_DAYS:
                    recent -= traded[day - TRADED_DAYS]
                if not missing:
                    self._add(r, opens, lows, traded)
                    recent += traded[day]
                fit[day] = (day - r_first >= YEAR and not missing and r.close >= MIN_PRICE
                            and recent >= MIN_TRADED * TRADED_DAYS)
            if self.first[-1] == r.day:
                r_first = r.day
                self._add(r, opens, lows, traded)
                recent = traded[r.day]
            self.last[-1] = r.day
        self.shares = share

    @staticmethod
    def _add(r: Day, opens: array, lows: array, traded: array) -> None:
        opens[r.day] = r.open / r.close if r.open > 0 else 1.0
        lows[r.day] = min(r.low / r.close if r.low > 0 else 1.0, opens[r.day], 1.0)
        traded[r.day] = r.close * r.volume


class History:
    """One history to test on: number 0 is what happened, the others are shuffled."""

    def __init__(self, prices: Prices, number: int) -> None:
        p = self.prices = prices
        days = p.days
        blocks = (days - 1) // MONTH
        order = list(range(blocks))
        # Whose moves each share has, month by month. The last part-month stays in place.
        self.source = [list(range(p.shares + 1)) for _ in range(blocks + 1)]
        if number:
            random = Random(number)
            random.shuffle(order)
            for b in range(blocks):
                swap = [s for s in range(1, p.shares + 1) if p.fit[s][b * MONTH + 1] and p.last[s] >= (b + 1) * MONTH + 1]
                sources = list(swap)
                random.shuffle(sources)
                for s, source in zip(swap, sources, strict=True):
                    self.source[b][s] = source
        self.close = [array("d", bytes(8 * (days + 1))) for _ in range(p.shares + 1)]
        self.sums = [array("d", bytes(8 * (days + 1))) for _ in range(p.shares + 1)]
        # Running totals of the log price, its square and its product with the day, for smoothness.
        self.logs = [tuple(array("d", bytes(8 * (days + 1))) for _ in range(3)) for _ in range(p.shares + 1)]
        market = self.market = [0.0, 1.0]
        for day in range(2, days + 1):
            b, at = divmod(day - 2, MONTH)
            market.append(p.market[order[b] * MONTH + at + 2] if b < blocks else p.market[day])
        for s in range(p.shares + 1):
            close, total, y, yy, dy = p.first_close[s], 0.0, 0.0, 0.0, 0.0
            closes, sums, (ys, yys, dys) = self.close[s], self.sums[s], self.logs[s]
            for day in range(p.first[s], p.last[s] + 1):
                if day > p.first[s]:
                    close *= market[day]
                    if s:
                        close *= p.excess[self.source[(day - 2) // MONTH][s]][day]
                closes[day] = close
                total += close
                sums[day] = total
                if s:
                    log = math.log(close)
                    y += log
                    yy += log * log
                    dy += log * day
                    ys[day], yys[day], dys[day] = y, yy, dy

    def average(self, share: int, day: int, over: int) -> float:
        return (self.sums[share][day] - self.sums[share][day - over]) / over

    def smoothness(self, share: int, day: int, over: int) -> float:
        """How closely the log price follows a straight line: 1 is perfectly (R squared)."""
        ys, yys, dys = self.logs[share]
        y, yy, dy = ys[day] - ys[day - over], yys[day] - yys[day - over], dys[day] - dys[day - over]
        spread_y = yy - y * y / over
        spread_day = over * (over * over - 1.0) / 12
        if spread_y < 1e-9:
            return 0.0
        together = dy - y * (day - (over - 1) / 2)
        return together * together / (spread_day * spread_y)

    def correlation(self, a: int, b: int, day: int) -> float:
        xs, ys = self.close[a], self.close[b]
        x = y = xx = yy = xy = 0.0
        for d in range(day - YEAR + 1, day + 1):
            i, j = xs[d] / xs[d - 1] - 1, ys[d] / ys[d - 1] - 1
            x += i
            y += j
            xx += i * i
            yy += j * j
            xy += i * j
        spread = (xx - x * x / YEAR) * (yy - y * y / YEAR)
        return (xy - x * y / YEAR) / math.sqrt(spread) if spread > 1e-18 else 0.0

    def picks(self, s: Settings, day: int, held: list[int], most: int) -> list[int]:
        """The shares to buy, best first."""
        found: list[tuple[int, float, float]] = []
        for share in range(1, self.prices.shares + 1):
            if (self.prices.last[share] >= day and self.prices.fit[share][day]
                    and self.close[share][day] > self.average(share, day, s.gate_days)):
                momentum = self.close[share][day - s.skip] / self.close[share][day - s.lookback] - 1
                found.append((share, momentum, self.smoothness(share, day, s.lookback)))
        n = len(found)
        if n < 2:
            return []
        scales = []
        for i in (1, 2):
            mean = square = 0.0
            for f in found:
                mean += f[i]
                square += f[i] * f[i]
            mean /= n
            square = square / n - mean * mean
            scales.append((mean, math.sqrt(square) if square > 1e-18 else 1.0))
        (m_mean, m_scale), (r_mean, r_scale) = scales
        weight = s.momentum_weight / 100
        ranked = sorted(
            ((weight * (m - m_mean) / m_scale + (1 - weight) * (r - r_mean) / r_scale, share) for share, m, r in found),
            key=lambda x: (-x[0], x[1]))
        chosen: list[int] = []
        for _, share in ranked[:SHORTLIST]:
            if len(chosen) == most:
                break
            if share not in held and all(
                    self.correlation(share, other, day) * 100 <= s.max_correlation for other in held + chosen):
                chosen.append(share)
        return chosen

    def test(self, s: Settings) -> Result:
        p = self.prices
        cash = before = peak = 1.0
        held: dict[int, list[float]] = {}  # share: quantity, stop
        sells: list[int] = []
        buys: list[int] = []
        target = total = squares = deepest = 0.0
        trades = 0
        stop = s.stop / 100

        def sell(share: int, price: float) -> None:
            nonlocal cash, trades
            cash += held.pop(share)[0] * price * (1 - COST)
            trades += 1

        for day in range(p.start, p.days + 1):
            source = self.source[(day - 2) // MONTH]
            for share in sells:
                if share in held:
                    sell(share, self.close[share][day] * p.open[source[share]][day])
            for share in buys:
                if p.last[share] >= day and target * (1 + COST) <= cash:
                    price = self.close[share][day] * p.open[source[share]][day]
                    held[share] = [target / price, price * (1 - stop)]
                    cash -= target * (1 + COST)
                    trades += 1
            sells, buys = [], []
            for share in list(held):
                close = self.close[share][day]
                limit = held[share][1]
                if close * p.low[source[share]][day] <= limit:
                    sell(share, min(limit, close * p.open[source[share]][day]))
                elif p.last[share] == day < p.days:
                    sell(share, close)  # its listing ended
                elif s.trailing and close * (1 - stop) > limit:
                    held[share][1] = close * (1 - stop)
            equity = cash
            for share, (quantity, _) in held.items():
                equity += quantity * self.close[share][day]
            if day > p.start:
                change = equity / before - 1
                total += change
                squares += change * change
            before = equity
            peak = max(peak, equity)
            deepest = max(deepest, 1 - equity / peak)

            if (day - p.start) % s.review_days == 0 and day < p.days:
                sells = [x for x in held if self.close[x][day] < self.average(x, day, s.gate_days)]
                kept = [x for x in held if x not in sells]
                if s.regime and self.close[0][day] < self.average(0, day, s.gate_days):
                    continue
                target = equity * min(s.risk / 100 / s.stop, MAX_POSITION)
                invested = 0.0
                for x in kept:
                    invested += held[x][0] * self.close[x][day]
                room = 0
                while room < MAX_NEW and invested + (room + 1) * target <= MAX_INVESTED * equity:
                    room += 1
                if room:
                    buys = self.picks(s, day, kept, room)
        return self._result(total, squares, before, deepest, trades)

    def hold_market(self) -> Result:
        """Buying the market on the first day and doing nothing: the plain alternative."""
        p, closes = self.prices, self.close[0]
        total = squares = deepest = 0.0
        peak = closes[p.start]
        for day in range(p.start + 1, p.days + 1):
            change = closes[day] / closes[day - 1] - 1
            total += change
            squares += change * change
            peak = max(peak, closes[day])
            deepest = max(deepest, 1 - closes[day] / peak)
        return self._result(total, squares, closes[p.days] / closes[p.start], deepest, 1)

    def _result(self, total: float, squares: float, growth: float, deepest: float, trades: int) -> Result:
        n = self.prices.days - self.prices.start
        spread = (squares - total * total / n) / (n - 1)
        score = total / n / math.sqrt(spread) * math.sqrt(YEAR) if spread > 1e-18 else 0.0
        return Result(score, growth ** (YEAR / n) - 1, deepest, trades)


# --- The matching check (B135) -------------------------------------------------------------

SAMPLE_SHARES, SAMPLE_DAYS, SAMPLE_START, SAMPLE_SEED = 40, 900, 300, 2026
SAMPLE_HISTORIES = (0, 1, 2)
# Each setting away from its default at least once, at both ends of its range.
SAMPLE_SETTINGS = [
    Settings(),
    Settings(gate_days=50, review_days=5, stop=10),
    Settings(gate_days=250, regime=0, trailing=0),
    Settings(lookback=63, skip=0, momentum_weight=0, risk=50),
    Settings(lookback=126, skip=42, momentum_weight=100, stop=15),
    Settings(max_correlation=30, regime=0, review_days=10),
    Settings(max_correlation=100, regime=0, review_days=63, stop=10, risk=75),
    Settings(gate_days=100, regime=0, review_days=5, trailing=0, stop=10, risk=50, max_correlation=60),
]


def sample() -> Iterator[Day]:
    """Made-up prices with every awkward case: late starts, early ends, missing days, splits,
    shares that are too cheap or hardly trade, and days with no opening price or low."""
    random = Random(SAMPLE_SEED)

    def move() -> float:  # around 0, at most 1.5 either way
        return (random.below(1001) + random.below(1001) + random.below(1001)) / 1000 - 1.5

    market = [move() for _ in range(SAMPLE_DAYS)]
    for share in range(SAMPLE_SHARES + 1):
        first = 1 + random.below(400) if share % 7 == 3 else 1
        last = 500 + random.below(350) if share % 9 == 4 else SAMPLE_DAYS
        price = 0.8 if share == 5 else 20.0 + random.below(80)
        volume = 100.0 if share == 6 else 1_000_000.0
        drift, split = (random.below(9) - 3) / 10_000, 1.0
        for day in range(1, SAMPLE_DAYS + 1):
            own = move() if share else 0.0
            gap, dip, missing = move(), move(), random.below(100) == 0
            price = price * (1 + 0.001 + market[day - 1] * 0.012 + drift + own * 0.03)
            if share == 8 and day == 600:
                split = 2.0
            if not first <= day <= last or (share and missing and first < day < last):
                continue
            close = price / split
            yield Day(
                share, day,
                0.0 if share == 9 and day % 50 == 0 else close * (1 + gap * 0.01),
                0.0 if share == 10 and day % 50 == 0 else close * (1 - abs(dip) * 0.02),
                close, volume * split, price)


def answers() -> list[tuple[int, int, Result]]:
    """Sample settings number, history number and result. The database must agree."""
    prices = Prices(sample(), SAMPLE_START)
    histories = {n: History(prices, n) for n in SAMPLE_HISTORIES}
    return [(i, n, h.test(s)) for i, s in enumerate(SAMPLE_SETTINGS, 1) for n, h in histories.items()]


def answers_json() -> str:
    """`answers` as sweeps.sql holds them: ten settings, the history, then the four results."""
    return "[" + ",".join(
        json.dumps([*astuple(SAMPLE_SETTINGS[i - 1]), n, *(round(x, 10) for x in astuple(r))], separators=(",", ":"))
        for i, n, r in answers()) + "]"


if __name__ == "__main__":
    print(answers_json())
