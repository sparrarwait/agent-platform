"""The UK tax heads-up checks (B98): current thresholds, and an alert for each tax line."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal as D

import pytest

from agent_platform.tax_check import DISCLAIMER, Action, YearToDate, check, heads_up, load, stale

RULES = load()
DAY = dt.date(2026, 12, 8)  # inside the tax year the config covers, and within its check window


def codes(action: Action, ytd: YearToDate | None = None, rules: dict | None = None) -> set[str]:
    return {a.code for a in check(action, ytd or YearToDate(), rules or RULES, today=DAY)}


def test_tax_thresholds_are_current():
    """Fails when the tax year ends or the numbers go unchecked too long: update config/uk_tax.yaml."""
    problems = stale(RULES, dt.date.today())
    assert not problems, "config/uk_tax.yaml: " + "; ".join(problems)


def test_tax_config_is_complete():
    assert RULES["valid_to"] - RULES["valid_from"] == dt.timedelta(days=364), "one tax year, 6 Apr to 5 Apr"
    assert (RULES["valid_from"].month, RULES["valid_from"].day) == (4, 6)
    assert RULES["sources"] and all(s.startswith("https://") for s in RULES["sources"])
    assert RULES["isa"]["lifetime_isa_allowance"] <= RULES["isa"]["allowance"]


def test_stale_thresholds_stop_every_action():
    later = dt.date(2027, 4, 6)
    alerts = check(Action("deposit", "isa", D(30), later), YearToDate(), RULES, today=later)
    assert alerts[0].level == "stop" and alerts[0].code == "RULES_STALE"


def test_a_normal_monthly_isa_deposit_is_quiet():
    assert codes(Action("deposit", "isa", D(30), DAY), YearToDate(isa_subscribed=D(240))) == set()
    assert codes(Action("buy", "isa", D(30), DAY, symbol="VWRP")) == set()


def test_isa_allowance_near_and_over():
    assert "ISA_NEAR_ALLOWANCE" in codes(Action("deposit", "isa", D(1000), DAY), YearToDate(isa_subscribed=D(17500)))
    assert "ISA_OVER_ALLOWANCE" in codes(Action("deposit", "isa", D(1000), DAY), YearToDate(isa_subscribed=D(19500)))


def test_flexible_isa_replacement_doesnt_use_allowance():
    ytd = YearToDate(isa_subscribed=D(20000), isa_withdrawn=D(5000))
    assert "ISA_OVER_ALLOWANCE" not in codes(Action("deposit", "isa", D(5000), DAY), ytd)
    rigid = {**RULES, "isa": {**RULES["isa"], "flexible": False}}
    assert "ISA_OVER_ALLOWANCE" in codes(Action("deposit", "isa", D(5000), DAY), ytd, rigid)


def test_leaving_the_isa_is_flagged():
    assert "ISA_WITHDRAWAL_FLEXIBLE" in codes(Action("withdraw", "isa", D(100), DAY))
    assert "ISA_TRANSFER" in codes(Action("transfer_out", "isa", D(100), DAY))
    assert "OUTSIDE_ISA" in codes(Action("deposit", "general", D(100), DAY))


def test_lifetime_isa_limit_and_charge():
    assert "LISA_OVER_ALLOWANCE" in codes(Action("deposit", "lifetime_isa", D(1000), DAY),
                                          YearToDate(lifetime_isa_subscribed=D(3500)))
    alerts = check(Action("withdraw", "lifetime_isa", D(1000), DAY), YearToDate(), RULES, today=DAY)
    assert any(a.code == "LISA_WITHDRAWAL_CHARGE" and "£250" in a.message for a in alerts)


def test_crypto_cant_go_in_the_isa():
    assert "ISA_INELIGIBLE" in codes(Action("buy", "isa", D(30), DAY, asset="crypto_etn"))


def test_gains_and_proceeds_outside_the_isa():
    sell = Action("sell", "general", D(2000), DAY, symbol="X", gain=D(1500))
    assert "CGT_OVER_EXEMPT" in codes(sell, YearToDate(general_gains=D(2000)))
    assert "CGT_OVER_EXEMPT" not in codes(sell)
    assert "SA_PROCEEDS" in codes(sell, YearToDate(general_proceeds=D(49000)))


def test_bed_and_breakfast_and_pooling():
    sold = Action("sell", "general", D(500), DAY - dt.timedelta(days=10), symbol="X", gain=D(-100))
    rebuy = Action("buy", "general", D(500), DAY, symbol="X")
    assert "BED_AND_BREAKFAST" in codes(rebuy, YearToDate(general_trades=[sold]))
    assert "BED_AND_BREAKFAST" not in codes(rebuy, YearToDate(general_trades=[Action(
        "sell", "general", D(500), DAY - dt.timedelta(days=31), symbol="X")]))
    held = Action("buy", "general", D(500), DAY - dt.timedelta(days=90), symbol="X")
    assert "SECTION_104" in codes(rebuy, YearToDate(general_trades=[held]))
    assert "LOSS_RECORD" in codes(Action("sell", "general", D(400), DAY, symbol="X", gain=D(-100)))


@pytest.mark.parametrize(("before", "code"), [(D(400), "DIVIDEND_OVER_ALLOWANCE"), (D(9950), "SA_DIVIDENDS")])
def test_dividends_outside_the_isa(before, code):
    assert code in codes(Action("dividend", "general", D(200), DAY), YearToDate(general_dividends=before))


def test_every_heads_up_carries_the_disclaimer():
    text = heads_up(check(Action("withdraw", "isa", D(100), DAY), YearToDate(), RULES, today=DAY))
    assert text.endswith(DISCLAIMER) and "Not tax advice" in text
    assert heads_up([]) == ""
