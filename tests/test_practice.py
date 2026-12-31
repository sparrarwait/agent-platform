"""Practice orders at Trading 212 (B193, B194): the plan, its second check, and the one switch."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from test_investment import FakeVenue
from test_mac_ansible import _plist
from test_paper import answer, put, sample_series
from test_platformd import EVENTS, Caller, ask, refused, service  # noqa: F401 - a fixture

from agent_platform import tax_check
from agent_platform.identity import registry
from agent_platform.investment import daily, gate, paper, practice
from agent_platform.investment.backtest import Settings
from agent_platform.investment.orderguard import EXECUTION
from agent_platform.investment.run import run_once
from agent_platform.journal import Journal
from agent_platform.reporting import daily_prices, prices

ROOT = Path(__file__).parent.parent
D = Decimal
RULES = tax_check.load(ROOT / "config" / "uk_tax.yaml")
DAY = "2026-12-22"  # a Tuesday
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
NAMES = {"AAA": "AAA_US_EQ", "BBB": "BBBOLD_US_EQ", "CCC": "CCC_US_EQ"}
CLOSES = {"AAA": (DAY, 100.0), "BBB": (DAY, 50.0), "CCC": (DAY, 20.0)}
RATE = D("1.25")
MOST = dict.fromkeys(NAMES.values(), D("1000"))


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "journal.db") as j:
        yield j


def twin(**change):
    settings = json.loads(json.dumps(paper.opening(Settings())))["settings"]
    return {"day": DAY, "positions": {}, "sells": [], "buys": ["AAA", "BBB"], "target": 800.0, "equity": 10000.0,
            "settings": settings} | change


def clean(journal, at=NOW, kind="reconcile.clean", **change):
    account = {"book": "demo", "currency": "GBP", "cash": "50000", "positions": {}, "open_orders": []} | change
    journal.append(EXECUTION, kind, account, at=at.isoformat())


def write(journal, state=None, now=NOW, names=NAMES, rate=(RATE, DAY), most=MOST):
    return practice.write_plan(journal, state or twin(), names, lambda wanted: CLOSES, lambda: rate, now, RULES, most)


def newest(journal):
    return list(journal.events(kind=practice.PLAN))[-1]


def follow(journal, account=None, now=NOW, allowed=tuple(NAMES.values()), cash="50000"):
    """The container's part, against a pretend broker."""
    event = practice.waiting(journal, now)
    assert event is not None
    venue = FakeVenue(cash=D(cash), prices=lambda s: D("80"))
    for symbol, quantity in (account or {}).items():
        venue._positions[symbol] = D(quantity)
    strategy = practice.FollowPlan(event, allowed, journal, venue, lambda: now)
    return strategy, strategy.decide(venue.account(), venue.capabilities())


# --- the plan --------------------------------------------------------------------------------

def test_the_plan_buys_the_twins_share_of_the_account_in_pounds(journal):
    clean(journal)
    assert "2 order(s)" in write(journal)
    orders = {o["symbol"]: o for o in newest(journal).payload["orders"]}
    assert set(orders) == {"AAA_US_EQ", "BBBOLD_US_EQ"}, "Trading 212's names, not ours"
    assert D(orders["AAA_US_EQ"]["quantity"]) == 50, "8% of 50,000 pounds, at 80 pounds a share"
    assert D(orders["BBBOLD_US_EQ"]["quantity"]) == 100
    assert D(orders["AAA_US_EQ"]["stop"]) == D(orders["AAA_US_EQ"]["price"]) * D("0.88")
    assert not list(journal.events(kind="order.intended")), "a plan is not an order"


@pytest.mark.parametrize("change", [
    {"positions": {"CCC": [1, 1]}},  # the twin's stop sold it during the day
    {"positions": {"AAA": [1, 1], "CCC": [1, 1]}, "sells": ["AAA"]},  # its review sells it at the next open
])
def test_a_share_the_twin_no_longer_holds_is_sold_whole(journal, change):
    """B194. Either way, the practice account sells at the next open."""
    clean(journal, positions={"AAA_US_EQ": "10.5", "CCC_US_EQ": "3"})
    write(journal, twin(buys=[], **change))
    assert [(o["symbol"], o["side"], o["quantity"]) for o in newest(journal).payload["orders"]] == [
        ("AAA_US_EQ", "SELL", "10.5")]


def test_a_stop_from_the_tax_check_means_no_plan(journal):
    """B98. Here the tax thresholds are for a year that has ended."""
    clean(journal)
    old = RULES | {"valid_to": NOW.date() - timedelta(days=1)}
    with pytest.raises(practice.PracticeError, match="tax check"):
        practice.write_plan(journal, twin(), NAMES, lambda wanted: CLOSES, lambda: (RATE, DAY), NOW, old, MOST)
    assert not list(journal.events(kind=practice.PLAN))


def test_there_is_no_catching_up_on_old_purchases(journal):
    """A share the twin holds and the account doesn't was missed. Buying it late is another trade."""
    clean(journal)
    write(journal, twin(buys=[], positions={"CCC": [1, 1]}))
    assert newest(journal).payload["orders"] == []
    assert practice.waiting(journal, NOW) is None


def test_a_share_without_a_clear_name_is_left_out_and_said(journal):
    clean(journal)
    write(journal, names={"AAA": "AAA_US_EQ"})
    p = newest(journal).payload
    assert len(p["orders"]) == 1 and p["left_out"][0]["share"] == "BBB"


def test_what_the_gateway_would_refuse_is_left_out_with_the_reason(journal):
    clean(journal, positions={"CCC_US_EQ": "30"})
    line = write(journal, twin(positions={}), most={"AAA_US_EQ": D("10"), "CCC_US_EQ": D("20")})
    p = newest(journal).payload
    assert p["orders"] == []
    why = {x["share"]: x["why"] for x in p["left_out"]}
    assert "at most 10" in why["AAA"] and "none" in why["BBB"] and "at most 20" in why["CCC"]
    assert "CAN'T SELL CCC" in line and "SELL AAA" not in line, "a holding that is stuck stands out in the log"


@pytest.mark.parametrize(("account", "rate", "why"), [
    ({"currency": "USD"}, (RATE, DAY), "not pounds"),
    ({"open_orders": ["7"]}, (RATE, DAY), "orders waiting"),
    ({"positions": {"XYZ_US_EQ": "1"}}, (RATE, DAY), "never bought"),
    ({}, (D("0.0125"), DAY), "rate"),
    ({}, (RATE, "2026-12-10"), "rate"),
    ({}, (RATE, "2026-12-30"), "rate"),
])
def test_no_plan_when_something_looks_wrong(journal, account, rate, why):
    clean(journal, **account)
    with pytest.raises(practice.PracticeError, match=why):
        write(journal, rate=rate)
    assert not list(journal.events(kind=practice.PLAN))


def test_no_plan_without_this_mornings_clean_check(journal):
    assert "clean" in write(journal)
    clean(journal, at=NOW - timedelta(days=1))
    assert "clean" in write(journal)
    clean(journal)
    clean(journal, kind="reconcile.halted", at=NOW + timedelta(minutes=1))
    assert "clean" in write(journal)
    assert not list(journal.events(kind=practice.PLAN))


def test_one_plan_a_day_and_none_too_late(journal):
    clean(journal)
    assert "too late" in write(journal, now=datetime(2026, 12, 23, 14, 21, tzinfo=UTC))  # 9:21 in New York
    write(journal)
    assert "already written" in write(journal)
    assert len(list(journal.events(kind=practice.PLAN))) == 1


# --- which share is which --------------------------------------------------------------------

def test_names_are_matched_only_when_there_is_exactly_one():
    def share(ticker, short, kind="STOCK", money="USD"):
        return {"ticker": ticker, "shortName": short, "type": kind, "currencyCode": money}

    listed = [share("FB_US_EQ", "META"), share("AAAl_EQ", "AAA", money="GBX"), share("DUP_US_EQ", "DUP"),
              share("DUP1_US_EQ", "DUP"), share("SPY_US_EQ", "SPY", kind="ETF"), share("NOW_US_EQ", "NOW")]
    assert practice.match(listed, ["META", "AAA", "DUP", "SPY", "NOW", "GONE"]) == {"META": "FB_US_EQ"}


@pytest.mark.parametrize("bad", [[], {"AAA": "AAA"}, {"AAA": "X_US_EQ", "BBB": "X_US_EQ"}, {"AAA": 3}])
def test_a_bad_list_of_names_is_refused(bad):
    with pytest.raises(practice.PracticeError):
        practice.check_names(bad)


def test_every_share_the_gateway_passes_is_one_of_ours():
    names = practice.check_names(yaml.safe_load((ROOT / "config" / "practice-shares.yaml").read_text()))
    assert set(registry.load().broker_gateway.max_quantity) <= set(names.values())
    assert not gate.NEVER & (set(names) | set(names.values()))


# --- the second look, in the container -------------------------------------------------------

def test_a_sound_plan_is_handed_over_once(journal):
    clean(journal)
    write(journal)
    event = practice.waiting(journal, NOW)
    venue = FakeVenue(cash=D("50000"), prices=lambda s: D("40"))
    strategy = practice.FollowPlan(event, NAMES.values(), journal, venue, lambda: NOW)
    record = run_once(journal, venue, strategy=strategy, book="demo")
    assert record["outcome"] == "ok" and len(record["orders"]) == 2 and strategy.refused == []
    assert practice.waiting(journal, NOW) is None, "never twice"


def test_a_plan_is_used_up_even_by_a_run_that_stopped(journal):
    clean(journal)
    write(journal)
    event = practice.waiting(journal, NOW)
    venue = FakeVenue(cash=D("50000"))
    strategy = practice.FollowPlan(event, NAMES.values(), journal, venue, lambda: NOW)
    record = run_once(journal, venue, strategy=strategy, book="demo", killswitch_engaged=lambda: True)
    assert record["outcome"] == "halted" and record["orders"] == []
    assert practice.waiting(journal, NOW) is None


def test_two_runs_that_saw_the_same_plan_place_it_once(journal):
    """Found in review: orders waiting for the open don't change the positions, so a second run saw nothing new."""
    clean(journal)
    write(journal)
    event = practice.waiting(journal, NOW)
    venue = FakeVenue(cash=D("50000"), prices=lambda s: D("40"))
    one, two = (practice.FollowPlan(event, NAMES.values(), journal, venue, lambda: NOW) for _ in range(2))
    venue.on_place = lambda request: setattr(venue, "account", lambda: before)  # nothing fills before the open
    before = venue.account()
    assert run_once(journal, venue, strategy=one, book="demo")["outcome"] == "ok"
    with pytest.raises(practice.HaltError, match="used already"):
        two.decide(before, venue.capabilities())


def test_an_order_already_waiting_stops_the_plan(journal, monkeypatch):
    clean(journal)
    write(journal)
    monkeypatch.setattr(FakeVenue, "open_orders", lambda self: ["one"])
    with pytest.raises(practice.HaltError, match="orders waiting"):
        follow(journal)


def test_the_pre_trade_check_looks_again(journal):
    clean(journal)
    write(journal)
    strategy, orders = follow(journal, allowed=("AAA_US_EQ",))
    assert orders == [] and {r["symbol"] for r in strategy.refused} == set(list(NAMES.values())[:2])
    # The account is poorer than the plan believed, so the same orders are now too big.
    strategy, orders = follow(journal, cash="20000")
    assert orders == [] and strategy.refused


def test_a_changed_account_or_an_old_plan_stops_the_run(journal):
    clean(journal, positions={"CCC_US_EQ": "3"})
    write(journal)
    with pytest.raises(practice.HaltError, match="isn't the one"):
        follow(journal, account={})
    event = practice.waiting(journal, NOW)
    late = datetime(2026, 12, 23, 14, 25, tzinfo=UTC)
    assert practice.waiting(journal, late) is None
    with pytest.raises(practice.HaltError, match="out of date"):
        practice.FollowPlan(event, NAMES.values(), journal, FakeVenue(), lambda: late).decide(None, None)


def test_only_the_macs_own_job_can_write_a_plan(journal):
    clean(journal)
    write(journal)
    real = newest(journal)
    journal.append(EXECUTION, practice.PLAN, real.payload | {"orders": []})
    assert practice.waiting(journal, NOW).seq == real.seq


# --- the twin ------------------------------------------------------------------------------------

def test_the_twin_starts_only_when_orders_are_switched_on(tmp_path, journal):
    series, folder = sample_series(), tmp_path / "prices"
    put(folder, series, 640)
    last = daily_prices.newest_day(folder / "SPY.csv.gz")
    now = datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(hours=34)
    _, off = paper.advance(journal, folder, lambda: answer(), now)
    assert practice.TWIN not in off
    put(folder, series, 641)
    last = daily_prices.newest_day(folder / "SPY.csv.gz")
    now = datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(hours=34)
    _, on = paper.advance(journal, folder, lambda: answer(), now, twin=True)
    assert on[practice.TWIN]["settings"] == on[paper.FIRST_BOOK]["settings"]


# --- the pound -------------------------------------------------------------------------------

def test_the_pounds_rate_is_asked_for_once_a_day(tmp_path):
    asked = []

    def getter(url, key):
        asked.append(url)
        return b'[{"date": "2026-12-21T00:00:00.000Z", "close": 1.3}, {"date": "2026-12-22T00:00:00.000Z", "close": 1.3412}]'

    assert daily_prices.fetch_pound(tmp_path, "k", NOW, getter)
    assert not daily_prices.fetch_pound(tmp_path, "k", NOW + timedelta(hours=2), getter)
    assert daily_prices.pound(tmp_path) == (D("1.3412"), DAY) and len(asked) == 1
    assert daily_prices.fetch_pound(tmp_path, "k", NOW + timedelta(hours=21), getter)


@pytest.mark.parametrize("bad", [b"", b"[]", b"{}", b"[{}]", b'[{"date": "x", "close": 1}]', b'[{"date": "2026-12-22", "close": null}]'])
def test_a_bad_answer_about_the_pound_leaves_no_rate(tmp_path, bad):
    with pytest.raises(prices.PriceError):
        daily_prices.fetch_pound(tmp_path, "k", NOW, lambda url, key: bad)
    with pytest.raises(prices.PriceError, match="no rate"):
        daily_prices.pound(tmp_path)


# --- one switch -----------------------------------------------------------------------------------

def test_practice_orders_are_switched_off():
    """Until the key has moved, seven clean days have passed and Chris says so."""
    assert registry.load().broker_gateway.orders_on is False


@pytest.mark.parametrize("change", [{"live": False}, {"max_orders_per_day": 0, "max_quantity": {}}])
def test_the_gateway_must_be_live_and_list_shares(tmp_path, change):
    raw = yaml.safe_load((ROOT / "config" / "agents.yaml").read_text())
    on = {"live": True, "max_orders_per_day": 5, "max_quantity": {"AAA_US_EQ": 100}}
    path = tmp_path / "agents.yaml"
    path.write_text(yaml.safe_dump(raw | {"broker_gateway": on}))
    assert registry.load(path).broker_gateway.orders_on
    path.write_text(yaml.safe_dump(raw | {"broker_gateway": on | change}))
    assert not registry.load(path).broker_gateway.orders_on


def test_execution_may_record_orders_only_while_they_are_on(service, tmp_path):  # noqa: F811
    order = {"kind": "order.intended", "payload": {}}
    execution = Caller(service.issuer, "execution")
    assert refused(service, execution, "POST", EVENTS, order) == 403
    raw = yaml.safe_load((tmp_path / "agents.yaml").read_text())
    raw["broker_gateway"] = {"live": True, "max_orders_per_day": 5, "max_quantity": {"AAA_US_EQ": 100}}
    (tmp_path / "agents.yaml").write_text(yaml.safe_dump(raw))
    assert ask(service, execution, "POST", EVENTS, order)["seq"]
    assert refused(service, execution, "POST", EVENTS, {"kind": "practice.plan", "payload": {}}) == 403
    assert refused(service, Caller(service.issuer, "ops"), "POST", EVENTS, order) == 403


def test_the_hourly_job_starts_nothing_without_a_plan(journal, tmp_path, capsys):
    def never():
        raise AssertionError("started")

    assert daily.check(journal, lambda: False, never, lambda: NOW, orders=True) == (0, "no practice plan is waiting")
    clean(journal)
    write(journal)
    assert daily.check(journal, lambda: True, never, lambda: NOW, orders=True)[0] == 1, "the kill switch"
    (tmp_path / "names").write_text(json.dumps(NAMES))
    args = [f"--{n}={tmp_path / n}" for n in ("journal", "killswitch", "agents-dir", "textfile-dir")]
    assert daily.main([*args, "--registry", str(ROOT / "config" / "agents.yaml"), "--orders",
                       f"--shares={tmp_path}/s", f"--names={tmp_path}/names", f"--found={tmp_path}/f"]) == 0
    assert "switched off" in capsys.readouterr().out


def test_the_macs_two_jobs_differ_only_in_when_and_what():
    check, orders = (_plist("agents", f"{n}.plist.j2")
                     for n in ("investment-check", "practice-orders"))
    said = orders["ProgramArguments"]
    at = said.index("--orders")
    assert [w for w in said[at:at + 7] if w.startswith("--")] == ["--orders", "--shares", "--names", "--found"]
    assert said[:at] + said[at + 7:] == check["ProgramArguments"]
    assert orders["StartInterval"] == 3600 and orders["UserName"] == check["UserName"]
