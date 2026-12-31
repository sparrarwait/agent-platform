"""The investment M0 skeleton (wave 6a): venues (B128), the OrderGuard (B129), reconcile or
halt (B130) and a journal entry for every run (B131)."""

from __future__ import annotations

import ast
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from agent_platform.appliance import render
from agent_platform.identity import registry as reg
from agent_platform.investment import run as run_mod
from agent_platform.investment import trading212 as t212
from agent_platform.investment.orderguard import (
    INTENDED,
    OPERATOR,
    REJECTED,
    RESOLVED,
    SUBMITTED,
    HaltError,
    OrderGuard,
)
from agent_platform.investment.reconcile import CLEAN, HALTED, clean_streak, reconcile
from agent_platform.investment.simulated import BacktestVenue, PaperVenue
from agent_platform.investment.venue import (
    AccountState,
    Capabilities,
    OrderOutcomeUnknown,
    OrderRejected,
    OrderRequest,
    OrderType,
    Side,
    Venue,
    VenueError,
    VenueOrder,
)
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "src" / "agent_platform" / "investment"
D = Decimal
T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "journal.db") as j:
        yield j


def prices(symbol: str) -> Decimal:
    return {"VUSA_EQ": D("80.00"), "AAPL_US_EQ": D("150.00")}[symbol]


class FakeVenue(BacktestVenue):
    """A backtest venue whose placement and records can be broken on purpose."""

    def __init__(self, **kw):
        kw.setdefault("cash", D("1000.00"))
        kw.setdefault("prices", prices)
        kw.setdefault("clock", lambda: datetime.now(UTC))
        super().__init__(**kw)
        self.fail_with: Exception | None = None
        self.place_after_failing = False
        self.extra_open: list[VenueOrder] = []
        self.calls: list[str] = []
        self.on_place = None

    def account(self):
        self.calls.append("account")
        return super().account()

    def open_orders(self):
        self.calls.append("open_orders")
        return super().open_orders() + self.extra_open

    def place_order(self, request):
        self.calls.append("place_order")
        if self.on_place:
            self.on_place(request)
        if self.fail_with is not None:
            if self.place_after_failing:
                super().place_order(request)  # it reached the venue, but we never heard back
            raise self.fail_with
        return super().place_order(request)


BUY = OrderRequest("VUSA_EQ", Side.BUY, D("2"))


# --- B128: one Venue interface, three implementations ----------------------------------


def _venues(tmp_path):
    demo = t212.Trading212Demo("k", "s", transport=lambda *a: (200, b"[]"), sleep=lambda s: None)
    return [BacktestVenue(cash=D(0), prices=prices), PaperVenue(tmp_path / "p.db", prices=prices), demo]


def test_three_venues_share_one_interface(tmp_path):
    venues = _venues(tmp_path)
    assert [v.environment for v in venues] == ["backtest", "paper", "demo"]
    for venue in venues:
        assert isinstance(venue, Venue)
        caps = venue.capabilities()
        assert isinstance(caps, Capabilities)
        assert OrderType.MARKET in caps.supported_order_types
    venues[1].close()


def _branches_on_venue_identity(tree: ast.AST) -> list[int]:
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            named = any(isinstance(s, ast.Attribute) and s.attr in {"environment", "name"} for s in sides)
            literal = any(isinstance(s, ast.Constant) and isinstance(s.value, str) for s in sides)
            if named and literal:
                lines.append(node.lineno)
    return lines


def test_strategy_and_risk_code_ask_capabilities_never_the_venue_name():
    # Only the venue implementations may know which venue they are (invariant 2, A4).
    allowed = {"venue.py", "simulated.py", "trading212.py"}
    found = {}
    for path in sorted(PKG.glob("*.py")):
        if path.name not in allowed:
            hits = _branches_on_venue_identity(ast.parse(path.read_text()))
            if hits:
                found[path.name] = hits
    assert not found, f"branching on venue identity: {found}"
    # And the check itself catches the pattern it exists for.
    assert _branches_on_venue_identity(ast.parse("if venue.environment == 'demo': pass"))


def test_no_code_path_can_reach_live_trading212():
    assert t212.HOST == "https://demo.trading212.com"
    for path in PKG.glob("*.py"):
        assert "live.trading212" not in path.read_text(), path.name
    with pytest.raises(TypeError):
        t212.Trading212Demo("k", "s", base_url="https://live.trading212.com")  # type: ignore[call-arg]


class FakeT212:
    """Records requests and answers from a table of canned responses."""

    def __init__(self, responses):
        self.responses = responses
        self.requests = []

    def __call__(self, method, url, headers, body):
        self.requests.append((method, url, headers, body))
        path = url.removeprefix(t212.HOST)
        answer = self.responses[(method, path.split("?")[0] if "cursor" not in path else path)]
        if isinstance(answer, Exception):
            raise answer
        status, payload = answer
        return status, payload if isinstance(payload, bytes) else json.dumps(payload).encode()


SUMMARY = {"id": 1, "currency": "GBP", "totalValue": 1234.56,
           "cash": {"availableToTrade": 100.10, "reservedForOrders": 0.20, "inPies": 0},
           "investments": {}}
POSITIONS = [{"instrument": {"ticker": "VUSA_EQ", "currency": "GBP"}, "quantity": 1.123456789}]


def _demo(responses, **kw):
    fake = FakeT212(responses)
    kw.setdefault("sleep", lambda s: None)
    return t212.Trading212Demo("key", "secret", transport=fake, **kw), fake


def test_trading212_reads_the_account_exactly_in_decimal():
    venue, fake = _demo({("GET", "/api/v0/equity/account/summary"): (200, SUMMARY),
                         ("GET", "/api/v0/equity/positions"): (200, POSITIONS)})
    account = venue.account()
    assert account == AccountState("GBP", D("100.30"), {"VUSA_EQ": D("1.123456789")})
    assert all(url.startswith("https://demo.trading212.com/api/v0/") for _, url, _, _ in fake.requests)
    assert fake.requests[0][2]["Authorization"] == "Basic a2V5OnNlY3JldA=="


@pytest.mark.parametrize("bad", [
    {"currency": "GBP"},
    {**SUMMARY, "currency": None},
    {**SUMMARY, "cash": {"availableToTrade": "lots"}},
])
def test_trading212_malformed_answers_fail_closed(bad):
    venue, _ = _demo({("GET", "/api/v0/equity/account/summary"): (200, bad),
                      ("GET", "/api/v0/equity/positions"): (200, POSITIONS)})
    with pytest.raises(VenueError):
        venue.account()


def test_trading212_duplicate_or_nameless_positions_fail_closed():
    for positions in ([POSITIONS[0], POSITIONS[0]], [{"quantity": 1}], {"not": "a list"}):
        venue, _ = _demo({("GET", "/api/v0/equity/account/summary"): (200, SUMMARY),
                          ("GET", "/api/v0/equity/positions"): (200, positions)})
        with pytest.raises(VenueError):
            venue.account()


def test_trading212_http_errors_halt():
    venue, _ = _demo({("GET", "/api/v0/equity/orders"): (429, b"slow down")})
    with pytest.raises(VenueError, match="429"):
        venue.open_orders()
    venue, _ = _demo({("GET", "/api/v0/equity/orders"): OSError("reset")})
    with pytest.raises(VenueError, match="connection failed"):
        venue.open_orders()


def test_trading212_spaces_calls_to_each_endpoint():
    slept = []
    clock = iter([0.0, 0.0, 1.0, 1.0, 1.0, 1.0])
    venue, _ = _demo({("GET", "/api/v0/equity/orders"): (200, [])},
                     sleep=slept.append, monotonic=lambda: next(clock))
    venue.open_orders()
    venue.open_orders()
    assert slept == [pytest.approx(t212.MIN_INTERVAL["orders"] - 1.0)]


def test_no_order_is_placed_on_trading212_until_m2():
    venue, fake = _demo({})
    assert venue.capabilities().places_orders is False
    with pytest.raises(OrderRejected, match="until M2"):
        venue.place_order(BUY)
    assert fake.requests == []


ORDER = {"id": 42, "ticker": "VUSA_EQ", "side": "SELL", "status": "FILLED", "type": "MARKET",
         "quantity": -0.5, "filledQuantity": -0.5, "filledValue": 40.0, "createdAt": "2026-12-14T09:01:00Z"}


def test_trading212_sell_sends_an_exact_negative_quantity():
    venue, fake = _demo({("POST", "/api/v0/equity/orders/market"): (200, ORDER)}, orders_enabled=True)
    order = venue.place_order(OrderRequest("VUSA_EQ", Side.SELL, D("0.10000000000000001")))
    body = fake.requests[0][3].decode()
    assert '"quantity":-0.10000000000000001' in body
    assert json.loads(body, parse_float=Decimal)["ticker"] == "VUSA_EQ"
    assert order.venue_order_id == "42" and order.side is Side.SELL and order.quantity == D("0.5")


@pytest.mark.parametrize(("answer", "error"), [
    ((400, b"bad ticker"), OrderRejected),
    ((429, b"slow down"), OrderRejected),
    ((408, b"timeout"), OrderOutcomeUnknown),
    ((502, b"bad gateway"), OrderOutcomeUnknown),
    (TimeoutError("read timed out"), OrderOutcomeUnknown),
    ((200, b"not json"), VenueError),
    ((200, {"id": 1}), OrderOutcomeUnknown),
])
def test_trading212_placement_that_might_have_happened_is_unknown_not_rejected(answer, error):
    venue, _ = _demo({("POST", "/api/v0/equity/orders/market"): answer}, orders_enabled=True)
    with pytest.raises(error):
        venue.place_order(BUY)


def test_trading212_refuses_order_types_it_does_not_support():
    venue, fake = _demo({}, orders_enabled=True)
    with pytest.raises(OrderRejected):
        venue.place_order(OrderRequest("VUSA_EQ", Side.BUY, D(1), OrderType.LIMIT))
    assert fake.requests == []


def test_trading212_history_follows_pages_and_filters_by_time():
    old = {**ORDER, "id": 1, "createdAt": "2026-12-01T09:00:00Z"}
    nxt = "/api/v0/equity/history/orders?limit=50&cursor=abc"
    venue, fake = _demo({
        ("GET", "/api/v0/equity/history/orders"): (200, {"items": [{"order": old, "fill": None}], "nextPagePath": nxt}),
        ("GET", nxt): (200, {"items": [{"order": {**ORDER, "filledValue": None},
                                        "fill": {"walletImpact": {"netValue": 39.5}}}], "nextPagePath": None}),
    })
    orders = venue.order_history(T0)
    assert [o.venue_order_id for o in orders] == ["42"]
    assert orders[0].filled_value == D("39.5")
    assert len(fake.requests) == 2


def test_trading212_history_refuses_a_redirect_off_the_api():
    venue, _ = _demo({("GET", "/api/v0/equity/history/orders"):
                      (200, {"items": [], "nextPagePath": "/api/v0/equity/orders/market"})})
    with pytest.raises(VenueError, match="nextPagePath"):
        venue.order_history(T0)


def test_trading212_endless_history_is_inconclusive():
    nxt = "/api/v0/equity/history/orders?limit=50&cursor=loop"
    page = (200, {"items": [], "nextPagePath": nxt})
    venue, _ = _demo({("GET", "/api/v0/equity/history/orders"): page, ("GET", nxt): page})
    with pytest.raises(VenueError, match="pages"):
        venue.order_history(T0)


def test_trading212_secret_file_is_the_one_secrets_fetch_writes(tmp_path):
    path = tmp_path / "t212.json"
    path.write_text(json.dumps({"api_key": "k", "api_secret": "s"}))
    assert t212.Trading212Demo.from_secret_file(path).environment == "demo"
    path.write_text("{}")
    with pytest.raises(VenueError) as info:
        t212.Trading212Demo.from_secret_file(path)
    assert "k" not in str(info.value).split(":")[-1]


def test_paper_venue_persists_between_runs(tmp_path):
    first = PaperVenue(tmp_path / "paper.db", prices=prices, starting_cash=D("500"))
    first.place_order(BUY)
    first.close()
    again = PaperVenue(tmp_path / "paper.db", prices=prices, starting_cash=D("999"))
    assert again.account() == AccountState("GBP", D("340.00"), {"VUSA_EQ": D("2")})
    assert [o.venue_order_id for o in again.order_history(T0 - timedelta(days=1))] == ["paper-1"]
    again.close()


def test_simulated_venues_refuse_what_the_account_cannot_do():
    venue = BacktestVenue(cash=D("100"), prices=prices)
    with pytest.raises(OrderRejected, match="cash"):
        venue.place_order(BUY)
    with pytest.raises(OrderRejected, match="holding"):
        venue.place_order(OrderRequest("VUSA_EQ", Side.SELL, D("1")))
    with pytest.raises(ValueError):
        OrderRequest("VUSA_EQ", Side.BUY, D("-1"))
    rich = BacktestVenue(cash=D("1000"), prices=prices)
    rich.place_order(BUY)
    rich.place_order(OrderRequest("VUSA_EQ", Side.SELL, D("2")))
    assert rich.account() == AccountState("GBP", D("1000.00"), {})


# --- B129: the OrderGuard write-ahead log ----------------------------------------------


def _kinds(journal):
    return [e.kind for e in journal.events() if e.kind.startswith("order.")]


def test_intent_is_committed_before_the_order_leaves(journal):
    venue = FakeVenue()
    venue.on_place = lambda request: seen.append(_kinds(journal))
    seen: list = []
    order = OrderGuard(journal, venue).submit("run1", BUY)
    assert seen == [[INTENDED]]
    assert _kinds(journal) == [INTENDED, SUBMITTED]
    assert journal.verify() == 2 and order.filled_quantity == D(2)


def test_a_refused_order_is_recorded_and_closes_the_intent(journal):
    venue = FakeVenue()
    venue.fail_with = OrderRejected("market closed")
    assert OrderGuard(journal, venue).submit("run1", BUY) is None
    assert _kinds(journal) == [INTENDED, REJECTED]
    assert OrderGuard(journal, venue).unresolved() == []


@pytest.mark.parametrize("error", [OrderOutcomeUnknown("timeout"), RuntimeError("bug")])
def test_an_unknown_outcome_is_left_open_and_never_retried(journal, error):
    venue = FakeVenue()
    venue.fail_with = error
    guard = OrderGuard(journal, venue)
    with pytest.raises(HaltError):
        guard.submit("run1", BUY)
    assert [i.request for i in guard.unresolved()] == [BUY]
    venue.fail_with = None
    with pytest.raises(HaltError, match="unresolved"):
        guard.submit("run2", BUY)
    assert venue.calls.count("place_order") == 1


def test_the_same_order_twice_in_one_run_is_refused(journal):
    guard = OrderGuard(journal, FakeVenue())
    guard.submit("run1", BUY)
    with pytest.raises(HaltError, match="never twice"):
        guard.submit("run1", BUY)
    guard.submit("run2", BUY)  # another run may


def test_a_venue_that_cannot_place_orders_is_never_asked(journal):
    venue, fake = _demo({})
    with pytest.raises(HaltError, match="cannot place"):
        OrderGuard(journal, venue).submit("run1", BUY)
    assert _kinds(journal) == [] and fake.requests == []


def test_recover_resolves_an_intent_from_exactly_one_matching_order(journal):
    venue = FakeVenue()
    venue.fail_with, venue.place_after_failing = OrderOutcomeUnknown("dropped"), True
    guard = OrderGuard(journal, venue)
    with pytest.raises(HaltError):
        guard.submit("run1", BUY)
    cid = guard.unresolved()[0].client_order_id
    assert guard.recover() == [cid]
    assert guard.unresolved() == []
    resolved = list(journal.events(kind=RESOLVED))[0].payload
    assert resolved["venue_order_id"] == "backtest-1" and resolved["how"] == "history"
    assert venue.calls.count("place_order") == 1


def test_recover_halts_when_the_venue_has_no_match(journal):
    venue = FakeVenue()
    venue.fail_with = OrderOutcomeUnknown("dropped")
    guard = OrderGuard(journal, venue)
    with pytest.raises(HaltError):
        guard.submit("run1", BUY)
    with pytest.raises(HaltError, match="need a person.*0 matching"):
        guard.recover()
    assert list(journal.events(kind=RESOLVED)) == []


def test_recover_halts_on_two_candidates_and_resolves_nothing(journal):
    venue = FakeVenue()
    venue.fail_with, venue.place_after_failing = OrderOutcomeUnknown("dropped"), True
    guard = OrderGuard(journal, venue)
    with pytest.raises(HaltError):
        guard.submit("run1", BUY)
    venue.fail_with = None
    BacktestVenue.place_order(venue, BUY)  # someone placed the same order by hand
    with pytest.raises(HaltError, match="2 matching"):
        guard.recover()
    assert list(journal.events(kind=RESOLVED)) == []


def test_a_person_resolves_what_the_history_cannot(journal):
    venue = FakeVenue()
    venue.fail_with = OrderOutcomeUnknown("dropped")
    guard = OrderGuard(journal, venue)
    with pytest.raises(HaltError):
        guard.submit("run1", BUY)
    cid = guard.unresolved()[0].client_order_id
    with pytest.raises(HaltError, match="how you checked"):
        guard.resolve_by_human(cid, None, " ")
    guard.resolve_by_human(cid, None, "Checked the T212 app: no order at 09:01")
    event = list(journal.events(kind=RESOLVED))[0]
    assert event.actor == OPERATOR and event.payload["how"] == "human"
    assert guard.unresolved() == []
    with pytest.raises(HaltError, match="not an unresolved"):
        guard.resolve_by_human(cid, None, "again")


# --- B130: reconcile or halt -----------------------------------------------------------


def test_the_first_reconciliation_adopts_the_broker(journal):
    venue = FakeVenue(positions={"VUSA_EQ": D("3")})
    rec = reconcile(journal, venue, OrderGuard(journal, venue), run_id="r1")
    assert rec.baseline and rec.account.positions == {"VUSA_EQ": D("3")}
    assert list(journal.events(kind=CLEAN))[0].payload["positions"] == {"VUSA_EQ": "3"}


def test_seven_clean_reconciliations_in_a_row(journal):
    venue = FakeVenue(positions={"VUSA_EQ": D("3")})
    guard = OrderGuard(journal, venue)
    for i in range(7):
        rec = reconcile(journal, venue, guard, run_id=f"r{i}")
    assert not rec.baseline
    assert clean_streak(journal, "backtest") == 7
    assert clean_streak(journal, "demo") == 0


def test_a_deliberately_broken_local_state_halts(journal):
    venue = FakeVenue(positions={"VUSA_EQ": D("3")})
    guard = OrderGuard(journal, venue)
    reconcile(journal, venue, guard, run_id="r1")
    venue._positions["VUSA_EQ"] = D("3.000001")  # the broker disagrees with what we expect
    with pytest.raises(HaltError, match=r"VUSA_EQ: expected 3, venue holds 3.000001"):
        reconcile(journal, venue, guard, run_id="r2")
    assert clean_streak(journal, "backtest") == 0
    assert list(journal.events(kind=HALTED))[0].payload["run_id"] == "r2"


def test_our_own_fills_are_expected(journal):
    venue = FakeVenue(positions={"VUSA_EQ": D("3")})
    guard = OrderGuard(journal, venue)
    reconcile(journal, venue, guard, run_id="r1")
    guard.submit("r1", BUY)
    guard.submit("r1", OrderRequest("AAPL_US_EQ", Side.BUY, D("1")))
    rec = reconcile(journal, venue, guard, run_id="r2")
    assert rec.account.positions == {"AAPL_US_EQ": D("1"), "VUSA_EQ": D("5")}
    assert rec.cash_unexplained_in == 0


def test_an_order_the_guard_never_placed_halts(journal):
    venue = FakeVenue()
    guard = OrderGuard(journal, venue)
    venue.extra_open = [VenueOrder("999", "VUSA_EQ", Side.BUY, D(1), D(0), D(0), "NEW", T0, True)]
    with pytest.raises(HaltError, match="999.*not placed through the OrderGuard"):
        reconcile(journal, venue, guard, run_id="r1")


def test_an_open_intent_halts_reconciliation(journal):
    venue = FakeVenue()
    venue.fail_with = OrderOutcomeUnknown("dropped")
    guard = OrderGuard(journal, venue)
    with pytest.raises(HaltError):
        guard.submit("r1", BUY)
    with pytest.raises(HaltError, match="intent"):
        reconcile(journal, venue, guard, run_id="r1")


def test_cash_that_leaves_halts_and_cash_that_arrives_is_adopted(journal):
    venue = FakeVenue()
    guard = OrderGuard(journal, venue)
    reconcile(journal, venue, guard, run_id="r1")
    venue._cash += D("30.00")  # the monthly ISA deposit (B95)
    rec = reconcile(journal, venue, guard, run_id="r2")
    assert rec.cash_unexplained_in == D("30.00")
    venue._cash -= D("0.04")  # rounding is tolerated
    reconcile(journal, venue, guard, run_id="r3")
    venue._cash -= D("10.00")
    with pytest.raises(HaltError, match="money left the account"):
        reconcile(journal, venue, guard, run_id="r4")


def test_a_currency_change_halts(journal):
    venue = FakeVenue()
    guard = OrderGuard(journal, venue)
    reconcile(journal, venue, guard, run_id="r1")
    venue._currency = "USD"
    with pytest.raises(HaltError, match="currency"):
        reconcile(journal, venue, guard, run_id="r2")


def test_a_journalled_order_missing_at_the_venue_halts(journal):
    venue = FakeVenue()
    guard = OrderGuard(journal, venue)
    reconcile(journal, venue, guard, run_id="r1")
    guard.submit("r1", BUY)
    venue._orders.clear()
    with pytest.raises(HaltError, match="not at the venue"):
        reconcile(journal, venue, guard, run_id="r2")


def test_partial_fills_open_at_a_reconciliation_are_counted_once(journal):
    venue = FakeVenue()
    guard = OrderGuard(journal, venue)
    reconcile(journal, venue, guard, run_id="r1")
    partial = VenueOrder("backtest-1", "VUSA_EQ", Side.BUY, D(2), D(1), D("80.00"), "PARTIALLY_FILLED",
                         datetime.now(UTC), True)
    venue.fail_with, venue.place_after_failing = None, False
    venue.place_order = lambda request: partial  # type: ignore[method-assign]
    guard.submit("r1", BUY)
    venue._positions, venue._cash, venue.extra_open = {"VUSA_EQ": D(1)}, D("920.00"), [partial]
    reconcile(journal, venue, guard, run_id="r2")
    done = VenueOrder("backtest-1", "VUSA_EQ", Side.BUY, D(2), D(2), D("160.00"), "FILLED", partial.created_at, False)
    venue.extra_open, venue._orders = [], [done]
    venue._positions, venue._cash = {"VUSA_EQ": D(2)}, D("840.00")
    rec = reconcile(journal, venue, guard, run_id="r3")
    assert rec.account.positions == {"VUSA_EQ": D(2)} and clean_streak(journal, "backtest") == 3
    assert rec.cash_unexplained_in == 0, "the half paid for before r2 is not counted again"


# --- B131: a journal entry for every run -----------------------------------------------


def _runs(journal):
    return [e.payload for e in journal.events(kind=run_mod.RUN)]


def test_a_clean_m0_run_does_nothing_and_says_so(journal):
    venue = FakeVenue()
    record = run_mod.run_once(journal, venue, run_id="r1")
    assert record["outcome"] == "ok" and record["orders"] == []
    assert record["steps"] == ["killswitch", "recover", "reconcile", "decide", "exits", "entries"]
    assert _runs(journal) == [record]
    assert "place_order" not in venue.calls
    assert journal.verify() == 2


def test_the_kill_switch_halts_before_the_venue_is_touched(journal, tmp_path):
    venue = FakeVenue()
    record = run_mod.run_once(journal, venue, killswitch_engaged=lambda: True)
    assert record["outcome"] == "halted" and "kill switch" in record["reason"]
    assert venue.calls == [] and len(_runs(journal)) == 1


def test_a_halted_reconciliation_is_still_journalled(journal):
    venue = FakeVenue()
    run_mod.run_once(journal, venue, run_id="r1")
    venue._positions["VUSA_EQ"] = D(1)
    record = run_mod.run_once(journal, venue, run_id="r2")
    assert record["outcome"] == "halted" and "VUSA_EQ" in record["reason"]
    assert record["steps"] == ["killswitch", "recover"]
    assert [r["outcome"] for r in _runs(journal)] == ["ok", "halted"]


def test_an_unexpected_error_halts_and_is_journalled(journal):
    venue = FakeVenue()
    venue.account = lambda: (_ for _ in ()).throw(KeyError("surprise"))  # type: ignore[method-assign]
    record = run_mod.run_once(journal, venue)
    assert record["outcome"] == "halted" and record["reason"].startswith("unexpected KeyError")


class SellThenBuy:
    name = "test"

    def decide(self, account, capabilities):
        return [BUY, OrderRequest("VUSA_EQ", Side.SELL, D("1"))]


def test_exits_go_before_entries(journal):
    venue = FakeVenue(positions={"VUSA_EQ": D("1")})
    record = run_mod.run_once(journal, venue, strategy=SellThenBuy())
    assert [o["side"] for o in record["orders"]] == ["SELL", "BUY"]
    assert record["outcome"] == "ok"


def test_the_command_line_runs_paper_and_halts_on_a_missing_demo_key(tmp_path, capsys):
    ks = tmp_path / "ks.json"
    ks.write_text('{"engaged": false}')
    args = ["--journal", str(tmp_path / "j.db"), "--killswitch-file", str(ks)]
    assert run_mod.main(["--venue", "paper", "--paper-state", str(tmp_path / "p.db"), *args]) == 0
    assert run_mod.main(["--venue", "demo", "--secret", str(tmp_path / "none.json"), *args]) == 2
    ks.write_text('{"engaged": true}')
    assert run_mod.main(["--venue", "paper", "--paper-state", str(tmp_path / "p.db"), *args]) == 2
    with Journal(tmp_path / "j.db") as j:
        assert [r["outcome"] for r in _runs(j)] == ["ok", "halted", "halted"]
        assert j.verify() == 4  # one reconciliation and three runs


# --- B47 and B128: execution is registered for Trading 212 demo only --------------------


def test_execution_is_registered_for_trading212_demo_only():
    registry = reg.load()
    assert registry.agents["execution"].egress == ("demo.trading212.com",)
    assert registry.agents["execution"].broker is True
    # Exact hostnames, compared as a set: the registry refuses wildcards (B47).
    broker_hosts = {host for agent in registry.agents.values() for host in agent.egress if host.endswith(".trading212.com")}
    assert broker_hosts == {"demo.trading212.com"}


def test_the_real_transport_only_speaks_tls_to_the_demo_host(monkeypatch):
    opened = []

    class Conn:
        def __init__(self, host, port, timeout, context):
            opened.append(("conn", host, port, context.check_hostname))

        def set_tunnel(self, host, port):
            opened.append(("tunnel", host, port))

        def request(self, method, path, body, headers):
            opened.append(("request", method, path))

        def getresponse(self):
            return type("R", (), {"status": 200, "read": lambda self: b"[]"})()

        def close(self):
            pass

    monkeypatch.setattr(t212.http.client, "HTTPSConnection", Conn)
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://watchman:3128")
    assert t212.https_transport("GET", t212.HOST + "/api/v0/equity/orders", {}, None) == (200, b"[]")
    assert opened == [("conn", "watchman", 3128, True), ("tunnel", "demo.trading212.com", 443),
                      ("request", "GET", "/api/v0/equity/orders")]
    monkeypatch.delenv("HTTPS_PROXY")
    opened.clear()
    t212.https_transport("GET", t212.HOST + "/api/v0/equity/orders", {}, None)
    assert opened[0] == ("conn", "demo.trading212.com", 443, True)
    for bad in ("https://live.trading212.com/api/v0/x", "file:///etc/passwd"):
        with pytest.raises(VenueError, match="outside"):
            t212.https_transport("GET", bad, {}, None)
    monkeypatch.setenv("HTTPS_PROXY", "socks5://proxy:1080")
    with pytest.raises(VenueError, match="http://"):
        t212.https_transport("GET", t212.HOST + "/api/v0/equity/orders", {}, None)


def test_an_order_is_written_the_one_way_the_gateway_accepts():
    """B163. The two are in different packages, so this is what keeps them the same."""
    venue, fake = _demo({("POST", render.BROKER_ORDER_PATH): (200, ORDER)}, orders_enabled=True)
    for side, quantity, sent in ((Side.BUY, "12", "12"), (Side.SELL, "0.0125", "-0.0125"), (Side.BUY, "1E+2", "100")):
        venue.place_order(OrderRequest("VUSAl_EQ", side, D(quantity)))
        found = re.fullmatch(render.BROKER_ORDER_BODY, fake.requests[-1][3].decode())
        assert found and found.groups() == (sent, "VUSAl_EQ")


def test_through_the_gateway_the_adapter_has_no_key():
    seen = []
    venue = t212.Trading212Demo.through_gateway(lambda *a: seen.append(a) or (200, b"[]"), sleep=lambda s: None)
    assert venue.open_orders() == [] and "Authorization" not in seen[0][2]
    assert not venue.capabilities().places_orders, "M2 switches orders on, not the route"
