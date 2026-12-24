"""Paper portfolios, their daily prices and the pre-trade check (B190 to B192)."""

from __future__ import annotations

import ast
import json
import os
from dataclasses import astuple, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from test_mac_ansible import _plist

from agent_platform.investment import backtest, gate, paper, practice
from agent_platform.investment.backtest import RANGES, SAMPLE_SETTINGS, History, Prices, Settings
from agent_platform.investment.gate import Proposal
from agent_platform.investment.reconcile import clean_streak
from agent_platform.investment.venue import Side
from agent_platform.journal import Journal
from agent_platform.reporting import daily_prices, prices

ROOT = Path(__file__).parent.parent
D = Decimal


def trading_days(n: int, first: date = date(2023, 1, 2)) -> list[str]:
    out, day = [], first
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


DAYS = trading_days(backtest.SAMPLE_DAYS)


def sample_series() -> dict[str, list[dict]]:
    """backtest.py's made-up prices, in the shape the Mac keeps them. S00 is the market."""
    series: dict[str, list[dict]] = {}
    for r in backtest.sample():
        series.setdefault(prices.MARKET if r.share == 0 else f"S{r.share:02}", []).append(
            {"day": DAYS[r.day - 1], "open": r.open, "low": r.low, "close": r.close, "volume": r.volume,
             "adj_close": r.adj_close})
    return series


@pytest.fixture(scope="module")
def series():
    return sample_series()


@pytest.fixture(scope="module")
def whole(series):
    p = Prices(backtest.sample(), backtest.SAMPLE_START)
    names = [prices.MARKET] + [f"S{n:02}" for n in range(1, p.shares + 1)]
    number = {d: i for i, d in enumerate(DAYS, 1)}
    closes = [{} for _ in range(p.days + 1)]
    for s, name in enumerate(names):
        for r in series[name]:
            closes[number[r["day"]]][s] = r["close"]
    return paper.Market(History(p, 0), names, ["", *DAYS], closes)


# --- the same rules as the sweeps (B190) -------------------------------------------------

@pytest.mark.parametrize("settings", SAMPLE_SETTINGS)
def test_a_portfolio_carried_forward_ends_where_the_backtest_does(whole, settings):
    p = whole.history.prices
    state = paper.opening(settings)
    for day in range(p.start, p.days + 1):
        # Only the backtest knows on the day itself that a listing has ended.
        state = paper.step(state, whole, day, gone=lambda m, s, d: p.last[s] == d < p.days)
        state = json.loads(json.dumps(state, sort_keys=True))  # as the journal keeps it
    want = whole.history.test(settings)
    years = (p.days - p.start) / backtest.YEAR
    assert (state["equity"] / paper.START) ** (1 / years) - 1 == pytest.approx(want.annual_return, abs=1e-9)
    assert state["deepest"] == pytest.approx(want.max_drawdown, abs=1e-9)
    assert state["trades"] == want.trades > 0
    assert state["refused"] == 0, "the pre-trade check agrees with sizing that is right"


def test_a_year_of_prices_decides_the_same_as_all_of_them(whole, series):
    s = Settings(regime=0, review_days=5)
    a = b = paper.opening(s)
    start = 600
    for day in range(start, start + 30):
        cut = {t: [r for r in rows if r["day"] <= DAYS[day - 1]] for t, rows in series.items()}
        m = paper.load({t: r for t, r in cut.items() if r}, DAYS[day - 2])
        assert len(m.days) - 1 <= paper.WINDOW + 1
        a = paper.step(a, m, len(m.days) - 1)
        b = paper.step(b, whole, day, gone=paper.ended)
        assert (a["buys"], a["sells"], sorted(a["positions"])) == (b["buys"], b["sells"], sorted(b["positions"]))
        assert a["equity"] == pytest.approx(b["equity"])
    assert a["trades"] > 0


def test_a_split_changes_nothing(series):
    """Tiingo restates every earlier adjusted price, and a portfolio must not notice."""
    s, day = Settings(regime=0, review_days=5), 640
    cut = {t: [r for r in rows if r["day"] <= DAYS[day - 1]] for t, rows in series.items()}
    cut = {t: r for t, r in cut.items() if r}
    m = paper.load(cut, DAYS[day - 12])
    state = paper.opening(s)
    for d in range(len(m.days) - 11, len(m.days) - 1):
        state = paper.step(state, m, d)
    assert state["positions"]
    again = paper.load({t: [r | {"adj_close": r["adj_close"] / 4} for r in rows] for t, rows in cut.items()}, DAYS[day - 2])
    one, two = paper.step(state, m, len(m.days) - 1), paper.step(state, again, len(again.days) - 1)
    assert one["equity"] == pytest.approx(two["equity"]) and one["buys"] == two["buys"]


# --- the daily job -----------------------------------------------------------------------

def put(folder: Path, series: dict[str, list[dict]], until: int, skip: tuple[str, ...] = ()) -> None:
    folder.mkdir(exist_ok=True)
    (folder / "shares.txt").write_text("\n".join(series) + "\n")
    for t, rows in series.items():
        rows = [r for r in rows if r["day"] <= DAYS[until - 1 - (t in skip)]]
        full = [{"ticker": t, "high": r["close"], "div_cash": 0.0, "split_factor": 1.0} | r for r in rows]
        prices.save(folder / f"{t}.csv.gz", full, "x")


def go(journal, folder, ask):
    """The job, the morning after the newest prices."""
    newest = daily_prices.newest_day(folder / "SPY.csv.gz")
    return paper.advance(journal, folder, ask, datetime(newest.year, newest.month, newest.day, tzinfo=UTC) + timedelta(hours=34))


def answer(*settings: Settings) -> bytes:
    rows = [{"question_id": "stop", "variant_id": n} | dict(zip(RANGES, astuple(s), strict=True))
            for n, s in enumerate(settings, 7)]
    return json.dumps({"items": [{"resultSet": {"items": rows}}]}).encode()


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "journal.db") as j:
        yield j


def test_each_day_is_worked_through_once_and_a_missed_one_later(tmp_path, journal, series):
    folder = tmp_path / "prices"
    put(folder, series, 600)
    line, current = go(journal, folder, lambda: answer())
    assert list(current) == [paper.FIRST_BOOK] and current[paper.FIRST_BOOK]["day"] == DAYS[599], line
    assert "nothing newer" in go(journal, folder, lambda: answer())[0]
    put(folder, series, 603)
    better = Settings(stop=10)
    go(journal, folder, lambda: answer(better, Settings()))
    events = [e.payload for e in journal.events(kind=paper.KIND)]
    assert [(e["book"], e["day"]) for e in events] == [
        ("starting-rules", DAYS[599]), ("starting-rules", DAYS[600]), ("starting-rules", DAYS[601]),
        ("starting-rules", DAYS[602]), ("variant-7", DAYS[602])], "a new one starts today, and the same rules never run twice"
    assert events[-1]["settings"] == list(astuple(better))


def test_a_new_portfolio_waits_if_the_next_open_has_passed(tmp_path, journal, series):
    folder = tmp_path / "prices"
    put(folder, series, 600)
    line, current = paper.advance(journal, folder, lambda: answer(), datetime.fromisoformat(DAYS[600] + "T19:30:00+00:00"))
    assert not current and "too late" in line and not list(journal.events())
    assert go(journal, folder, lambda: answer())[1]


def test_the_next_open_skips_the_weekend_and_follows_new_yorks_clock():
    assert datetime(2026, 12, 23, 14, 29, tzinfo=UTC) < practice.next_open("2026-12-22")
    assert datetime(2026, 12, 23, 14, 30, tzinfo=UTC) >= practice.next_open("2026-12-22")
    assert datetime(2026, 12, 28, 14, 29, tzinfo=UTC) < practice.next_open("2026-12-25")
    assert datetime(2026, 7, 2, 13, 30, tzinfo=UTC) >= practice.next_open("2026-07-01")


def test_a_run_cut_short_is_finished_by_the_next(tmp_path, journal, series, monkeypatch):
    folder = tmp_path / "prices"
    put(folder, series, 600)
    go(journal, folder, lambda: answer(Settings(stop=10)))
    put(folder, series, 601)
    real, calls = paper.step, []

    def fails_second(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("power cut")
        return real(*a, **k)

    monkeypatch.setattr(paper, "step", fails_second)
    with pytest.raises(OSError):
        go(journal, folder, lambda: answer())
    monkeypatch.setattr(paper, "step", real)
    go(journal, folder, lambda: answer())
    got = sorted((e.payload["book"], e.payload["day"]) for e in journal.events(kind=paper.KIND))
    assert got == [(b, d) for b in ("starting-rules", "variant-7") for d in (DAYS[599], DAYS[600])]


def test_nothing_is_decided_on_half_a_day(tmp_path, journal, series):
    folder = tmp_path / "prices"
    put(folder, series, 600)
    go(journal, folder, lambda: answer())
    put(folder, series, 601, skip=tuple(f"S{n:02}" for n in range(1, 20)))
    line, current = go(journal, folder, lambda: answer())
    assert "isn't complete" in line and current[paper.FIRST_BOOK]["day"] == DAYS[599]


def test_an_unreachable_database_only_delays_new_portfolios(tmp_path, journal, series):
    folder = tmp_path / "prices"
    put(folder, series, 600)

    def down():
        raise paper.database.CheckError("the database could not be reached")

    line, current = go(journal, folder, down)
    assert list(current) == [paper.FIRST_BOOK] and "could not be reached" in line


@pytest.mark.parametrize("bad", [b"{}", b"nonsense", answer(Settings()).replace(b'"stop": 12', b'"stop": 40')])
def test_rules_outside_the_agreed_ranges_never_get_a_portfolio(bad):
    with pytest.raises(paper.PaperError):
        paper.passed(bad)


def test_only_a_finished_question_that_beat_luck_counts():
    assert "a.status = 'answered' AND a.best_beats >= 95" in paper.PASSED
    sql = (ROOT / "infra/oci/reporting/sweep-views.sql").read_text()
    for view in ("sweep_answers", "sweep_settings"):
        assert f"GRANT READ ON reporting.{view} TO reporting_reader;" in sql


def test_the_trading_212_count_never_sees_a_paper_portfolio(tmp_path, journal, series):
    folder = tmp_path / "prices"
    put(folder, series, 600)
    go(journal, folder, lambda: answer())
    assert {e.kind for e in journal.events()} == {paper.KIND} and clean_streak(journal, "demo") == 0
    tree = ast.parse((ROOT / "src/agent_platform/investment/paper.py").read_text())
    imported = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert not imported & {"trading212", "Trading212Demo", "OrderGuard", "orderguard"}


def test_switched_off_means_nothing_happens(tmp_path, capsys):
    shipped = yaml.safe_load((ROOT / "config/paper-portfolios.yaml").read_text())
    assert set(shipped) == {"live"} and isinstance(shipped["live"], bool)
    config = tmp_path / "c.json"
    config.write_text('{"live": false}')
    args = ["--config", str(config)]
    for name in ("registry", "names", "tax", "folder", "journal", "killswitch", "settings", "textfile-dir"):
        args += [f"--{name}", str(tmp_path / name)]
    assert paper.main(args) == 0 and "switched off" in capsys.readouterr().out
    assert not (tmp_path / "journal").exists() and not (tmp_path / "textfile-dir").exists()
    config.write_text('{"live": "yes"}')
    assert paper.main(args) == 1


def test_the_kill_switch_stops_the_portfolios(tmp_path, capsys):
    config = tmp_path / "c.json"
    config.write_text('{"live": true}')
    args = ["--config", str(config)]
    for name in ("registry", "names", "tax", "folder", "journal", "killswitch", "settings", "textfile-dir"):
        args += [f"--{name}", str(tmp_path / name)]
    assert paper.main(args) == 0, "no switch file reads as on"
    assert "kill switch is on" in capsys.readouterr().out and not (tmp_path / "journal").exists()


def test_the_mac_runs_it_hourly_with_the_same_switch_as_the_prices():
    job, fetching = _plist("reporting", "paper.plist.j2"), _plist("reporting", "prices.plist.j2")
    assert job["StartInterval"] == 3600 and "RunAtLoad" not in job
    args, other = job["ProgramArguments"], fetching["ProgramArguments"]
    assert args[args.index("--config") + 1] == other[other.index("--paper") + 1]
    assert args[args.index("--folder") + 1] == other[other.index("--folder") + 1]


def test_the_numbers_for_grafana(tmp_path, journal, series):
    folder = tmp_path / "prices"
    put(folder, series, 600)
    _, current = go(journal, folder, lambda: answer())
    paper.record(tmp_path, current)
    text = (tmp_path / "paper.prom").read_text()
    assert 'platform_paper_return{book="starting-rules"} 0.0' in text and "platform_paper_refused_orders 0.0" in text


# --- the pre-trade check (B191) -----------------------------------------------------------

TODAY = date(2026, 12, 23)
GOOD = Proposal("AAA", Side.BUY, D("8"), D("100"), TODAY, D("88"))
ROOM = {"cash": D("10000"), "holdings": {}, "allowed": {"AAA", "BBB", "CCC", "NOW"}, "today": TODAY}


def test_a_sound_order_passes():
    assert gate.check([GOOD], **ROOM).passed == [GOOD]


@pytest.mark.parametrize(("change", "why"), [
    ({"quantity": D("10.1")}, "10%"),
    ({"quantity": D("9")}, "more than 1%"),
    ({"quantity": D("NaN")}, "positive"),
    ({"quantity": D("-8")}, "positive"),
    ({"price": 100.0}, "positive"),
    ({"price": D("0.5"), "stop": D("0.44")}, "costs less"),
    ({"stop": None}, "no stop"),
    ({"stop": D("80")}, "10% to 15%"),
    ({"stop": D("95")}, "10% to 15%"),
    ({"symbol": "NOW"}, "never traded"),
    ({"symbol": "ZZZ"}, "isn't one of"),
    ({"price_day": TODAY - timedelta(days=6)}, "its price is from"),
    ({"price_day": TODAY + timedelta(days=1)}, "its price is from"),
])
def test_an_unsound_order_is_refused(change, why):
    verdict = gate.check([replace(GOOD, **change)], **ROOM)
    assert not verdict.passed and why in verdict.refused[0][1]


def test_the_account_as_a_whole_stays_inside_the_limits():
    full = {f"H{n}": (D(1), D(870)) for n in range(10)}
    assert "less than 10%" in gate.check([GOOD], **ROOM | {"cash": D("1300"), "holdings": full}).refused[0][1]
    assert "already" in gate.check([GOOD], **ROOM | {"holdings": {"AAA": (D(1), D(100))}}).refused[0][1]
    assert "already" in gate.check([GOOD, GOOD], **ROOM).refused[0][1]
    three = [replace(GOOD, symbol=s) for s in ("AAA", "BBB", "CCC")]
    assert "more than 2" in gate.check(three, **ROOM).refused[0][1]
    assert "don't make sense" in gate.check([GOOD], **ROOM | {"cash": D("NaN")}).refused[0][1]


def test_one_bad_order_stops_every_purchase_but_no_sound_sale():
    sale = Proposal("OLD", Side.SELL, D(1), D(50), TODAY)
    account = ROOM | {"holdings": {"OLD": (D(1), D(50))}}
    verdict = gate.check([sale, GOOD, replace(GOOD, symbol="ZZZ")], **account)
    assert verdict.passed == [sale] and len(verdict.refused) == 2
    assert "only 1" in gate.check([replace(sale, quantity=D(2))], **account).refused[0][1]
    assert not gate.check([sale, sale], **account).passed[1:], "never sold twice"


def test_no_random_order_gets_past_the_limits():
    random = backtest.Random(1)
    passed = 0
    for _ in range(3000):
        price = D(random.below(300) + 1)
        p = Proposal("AAA", Side.BUY, D(random.below(4000)) / 100, price, TODAY, price * (random.below(30) + 75) / 100)
        held = {f"H{n}": (D(1), D(random.below(1200) + 1)) for n in range(random.below(10))}
        cash = D(random.below(10000))
        if gate.check([p], cash=cash, holdings=held, allowed={"AAA"}, today=TODAY).passed:
            passed += 1
            equity = cash + sum(x for _, x in held.values())
            cost = p.quantity * p.price
            penny = D("0.01")
            assert cost <= cash and cost <= equity / 10 + penny
            assert equity - cash + cost <= equity * 9 / 10 + penny
            assert D("0.10") <= 1 - p.stop / p.price <= D("0.15")
            assert p.quantity * (p.price - p.stop) <= equity / 100 + penny
    assert passed > 50, "the test reaches orders that do pass"


def test_a_stop_only_moves_up():
    assert gate.stop_may_move(D(88), D(90)) and gate.stop_may_move(D(88), D(88))
    assert not gate.stop_may_move(D(88), D("87.99")) and not gate.stop_may_move(D(88), D("NaN"))


def test_the_check_shares_nothing_with_the_sizing():
    tree = ast.parse((ROOT / "src/agent_platform/investment/gate.py").read_text())
    modules = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert modules <= {"__future__", "collections.abc", "dataclasses", "datetime", "decimal", "venue"}
    # And a sweep can never ask for more than it allows.
    assert D(str(backtest.MAX_POSITION)) == gate.MOST_IN_ONE_SHARE and backtest.MAX_NEW == gate.MOST_PURCHASES
    assert D(str(backtest.MAX_INVESTED)) == gate.MOST_INVESTED and backtest.MIN_PRICE >= gate.CHEAPEST_SHARE
    assert [D(n) / 100 for n in RANGES["stop"]] == [gate.CLOSEST_STOP, gate.FURTHEST_STOP]
    assert D(RANGES["risk"][1]) / 10000 == gate.MOST_LOST_AT_A_STOP


def test_a_mistake_in_the_sizing_is_caught(whole, monkeypatch):
    fresh = {"positions": {}, "equity": 10_000.0, "cash": 10_000.0, "refused": 0}
    s = Settings(regime=0)
    good, bad = dict(fresh), dict(fresh)
    paper._decide(good, s, whole, 600)
    assert good["buys"] and not good["refused"]
    monkeypatch.setattr(paper, "MAX_POSITION", 0.5)
    object.__setattr__(s, "risk", 300)  # three times too much
    paper._decide(bad, s, whole, 600)
    assert bad["buys"] == [] and bad["refused"] == len(bad["refusals"]) > 0


# --- the newest days (B192) -----------------------------------------------------------------

NOW = datetime(2026, 12, 23, 9, tzinfo=UTC)  # the 22nd is final
KEY = "k" * 40


def rows(*days, close=10.0, adj=None):
    return [{"date": f"{d}T00:00:00.000Z", "open": close, "high": close, "low": close, "close": close, "volume": 100,
             "divCash": 0.0, "splitFactor": 1.0, "adjClose": adj or close} for d in days]


class Tiingo:
    def __init__(self, days=("2026-12-18", "2026-12-21", "2026-12-22"), close=10.0, adj=None, bad=()):
        self.days, self.close, self.adj, self.bad, self.calls = days, close, adj, bad, []

    def __call__(self, url, key):
        ticker, start = url.split("/")[5], url.split("startDate=")[1]
        self.calls.append((ticker, start))
        if ticker in self.bad:
            raise prices.BadShare("HTTP 500")
        return json.dumps(rows(*(d for d in self.days if d >= start), close=self.close, adj=self.adj)).encode()


@pytest.fixture
def folder(tmp_path):
    saved = NOW - timedelta(days=3)
    (tmp_path / "shares.txt").write_text("AAA\nBBB\nGONE\nSPY\n")
    for t in ("AAA", "BBB", "GONE", "SPY"):
        days = ("2020-01-02",) if t == "GONE" else ("2026-12-17", "2026-12-18")
        path = tmp_path / f"{t}.csv.gz"
        prices.save(path, prices.parse(t, json.dumps(rows(*days)).encode()), "x")
        os.utime(path, (saved.timestamp(), saved.timestamp()))
    return tmp_path


def test_a_day_is_final_at_eight_in_new_york():
    assert daily_prices.last_final_day(NOW) == date(2026, 12, 22)
    assert daily_prices.last_final_day(datetime(2026, 12, 24, 0, 59, tzinfo=UTC)) == date(2026, 12, 22)
    assert daily_prices.last_final_day(datetime(2026, 12, 24, 1, 0, tzinfo=UTC)) == date(2026, 12, 23)
    assert daily_prices.last_final_day(datetime(2026, 12, 28, 9, tzinfo=UTC)) == date(2026, 12, 25)


def test_the_newest_days_are_fetched_once_market_first(folder):
    t = Tiingo()
    assert daily_prices.fetch(folder, KEY, NOW, 40, t, pause=0) == 0
    assert t.calls == [("SPY", "2026-12-18"), ("AAA", "2026-12-18"), ("BBB", "2026-12-18")], "and not one that ended"
    assert daily_prices.fetch(folder, KEY, NOW + timedelta(hours=1), 40, t, pause=0) == 0 and len(t.calls) == 3
    assert [r["day"] for r in daily_prices.joined(folder, "AAA")] == [
        "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]
    assert not list(folder.glob("*.tmp")) and len(list(folder.glob("*.csv.gz"))) == 4, "the sweeps' files are untouched"


def test_it_stays_inside_the_hours_allowance(folder):
    t = Tiingo()
    assert daily_prices.fetch(folder, KEY, NOW, 3, t, pause=0) == 1 and len(t.calls) == 2
    assert daily_prices.fetch(folder, KEY, NOW, 0, t, pause=0) == 1 and len(t.calls) == 2
    assert daily_prices.fetch(folder, KEY, NOW, 40, t, pause=0) == 0 and len(t.calls) == 3


def test_a_holiday_costs_only_the_markets_request(folder):
    t = Tiingo(days=("2026-12-18", "2026-12-21"))
    daily_prices.fetch(folder, KEY, NOW, 40, t, pause=0)
    assert [c[0] for c in t.calls] == ["SPY"]


def test_todays_unfinished_prices_are_left_out(folder):
    t = Tiingo(days=("2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"))
    daily_prices.fetch(folder, KEY, NOW, 40, t, pause=0)
    assert daily_prices.joined(folder, "SPY")[-1]["day"] == "2026-12-22"


def test_new_days_join_the_old_across_a_dividend_or_split(folder):
    daily_prices.fetch(folder, KEY, NOW, 40, Tiingo(adj=5.0), pause=0)
    assert {r["adj_close"] for r in daily_prices.joined(folder, "AAA")} == {5.0}


def test_a_changed_price_brings_the_whole_history_again(folder):
    t = Tiingo(days=("2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"), close=11.0)
    daily_prices.fetch(folder, KEY, NOW, 40, t, pause=0)
    assert ("AAA", prices.FIRST_DAY) in t.calls
    assert {r["close"] for r in daily_prices.joined(folder, "AAA")} == {11.0}


def test_one_bad_share_waits_for_tomorrow(folder):
    t = Tiingo(bad=("AAA",))
    assert daily_prices.fetch(folder, KEY, NOW, 40, t, pause=0) == 0
    assert daily_prices.joined(folder, "AAA")[-1]["day"] == "2026-12-18"
    assert daily_prices.joined(folder, "BBB")[-1]["day"] == "2026-12-22"
