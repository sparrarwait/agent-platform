"""UK tax heads-up checks: flag an action that might have a tax consequence (decision B98).

NOT TAX ADVICE. This does not calculate tax. It raises an alert when an action looks like it
could cross a UK tax line (the ISA allowance, leaving the ISA wrapper, capital gains or
dividends outside an ISA, a Self Assessment trigger), so a person looks before going ahead.

The platform's plan (B95) is that everything stays in the Trading 212 Stocks ISA, so in
normal running nothing fires. The checks exist for the decision with unintended consequences.

Thresholds live in config/uk_tax.yaml, one tax year at a time. When that file is out of
date every check also raises a `stop`, so stale numbers are never trusted quietly.

    alerts = check(Action("deposit", "isa", Decimal("500"), date.today()), YearToDate())
    print(heads_up(alerts))

Levels: `stop` means don't go ahead without a person checking; `warn` means a tax
consequence is likely; `info` means worth knowing, usually nothing to do.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml

RULES = Path(__file__).resolve().parents[2] / "config" / "uk_tax.yaml"
# Re-check after each Budget: CI fails if the thresholds haven't been looked at for this long.
MAX_CHECK_AGE_DAYS = 200

DISCLAIMER = (
    "Not tax advice: an automatic heads-up from fixed thresholds, not a tax calculation. "
    "Check gov.uk or ask an accountant before acting on it."
)

Kind = Literal["deposit", "withdraw", "transfer_out", "buy", "sell", "dividend"]
Account = Literal["isa", "lifetime_isa", "general"]
ISA_ACCOUNTS = {"isa", "lifetime_isa"}


@dataclass(frozen=True)
class Action:
    """Something the platform (or Chris) is about to do. Amounts are pounds.

    `amount` is the cash moved: the deposit, withdrawal or transfer, the purchase cost, the
    sale proceeds, or the dividend received. `gain` is proceeds minus cost, for a sale.
    """

    kind: Kind
    account: Account
    amount: Decimal
    on: dt.date
    symbol: str = ""
    asset: str = "share"
    gain: Decimal = Decimal(0)


@dataclass
class YearToDate:
    """What has already happened this tax year, across all accounts. Pounds."""

    isa_subscribed: Decimal = Decimal(0)  # all ISAs together, Lifetime ISA included
    isa_withdrawn: Decimal = Decimal(0)  # from a flexible ISA, not yet replaced
    lifetime_isa_subscribed: Decimal = Decimal(0)
    general_proceeds: Decimal = Decimal(0)  # sale proceeds outside the ISA
    general_gains: Decimal = Decimal(0)  # net gains outside the ISA
    general_dividends: Decimal = Decimal(0)  # dividends outside the ISA
    general_trades: list[Action] = field(default_factory=list)  # buys and sells outside the ISA


@dataclass(frozen=True)
class Alert:
    level: Literal["stop", "warn", "info"]
    code: str
    message: str


def load(path: Path = RULES) -> dict:
    return yaml.safe_load(path.read_text())


def stale(rules: dict, today: dt.date, on: dt.date | None = None) -> list[str]:
    """Why the thresholds can't be trusted for `on` (default today). Empty means current."""
    problems = []
    if today > rules["valid_to"]:
        problems.append(f"the {rules['tax_year']} tax year ended on {rules['valid_to']}")
    if (today - rules["checked"]).days > MAX_CHECK_AGE_DAYS:
        problems.append(f"thresholds last checked {rules['checked']}, over {MAX_CHECK_AGE_DAYS} days ago")
    if on and not rules["valid_from"] <= on <= rules["valid_to"]:
        problems.append(f"{on} is outside the {rules['tax_year']} tax year")
    return problems


def _gbp(x: Decimal) -> str:
    return f"£{x:,.0f}"


def _d(x) -> Decimal:
    return Decimal(str(x))


def check(
    action: Action, ytd: YearToDate, rules: dict | None = None, today: dt.date | None = None
) -> list[Alert]:
    """Every heads-up for `action`, most serious first. An empty list means nothing to flag."""
    rules = rules or load()
    today = today or dt.date.today()
    alerts: list[Alert] = []

    if problems := stale(rules, today, action.on):
        alerts.append(Alert("stop", "RULES_STALE", "Tax thresholds are out of date (" + "; ".join(problems)
                            + "). Update config/uk_tax.yaml before trusting these checks."))

    isa = rules["isa"]
    in_isa = action.account in ISA_ACCOUNTS

    if not in_isa:
        alerts.append(Alert("warn", "OUTSIDE_ISA", f"This {action.kind} is outside the ISA. Capital gains "
                            "and dividends here can be taxable and need records; the plan (B95) is ISA only."))

    if action.kind == "deposit" and in_isa:
        allowance = _d(isa["allowance"])
        replaced = ytd.isa_withdrawn if isa["flexible"] and action.account == "isa" else Decimal(0)
        used = max(ytd.isa_subscribed - replaced, Decimal(0))
        after = used + action.amount
        if after > allowance:
            alerts.append(Alert("stop", "ISA_OVER_ALLOWANCE", f"This deposit would take ISA subscriptions to "
                                f"{_gbp(after)}, over the {_gbp(allowance)} allowance. HMRC can void the excess."))
        elif after >= allowance * _d(isa["warn_at_fraction"]):
            alerts.append(Alert("warn", "ISA_NEAR_ALLOWANCE", f"{_gbp(after)} of the {_gbp(allowance)} ISA "
                                f"allowance used after this; {_gbp(allowance - after)} left until 5 April."))
        if action.account == "lifetime_isa":
            limit = _d(isa["lifetime_isa_allowance"])
            if ytd.lifetime_isa_subscribed + action.amount > limit:
                alerts.append(Alert("stop", "LISA_OVER_ALLOWANCE",
                                    f"Lifetime ISA deposits would exceed {_gbp(limit)} this tax year."))

    if action.kind == "withdraw" and action.account == "isa":
        if isa["flexible"]:
            alerts.append(Alert("info", "ISA_WITHDRAWAL_FLEXIBLE", "Flexible ISA: this can be paid back into the "
                                "same ISA by 5 April without using allowance. After that, it is gone for good."))
        else:
            alerts.append(Alert("warn", "ISA_WITHDRAWAL_PERMANENT", "This ISA isn't flexible: paying the money "
                                "back in later uses new allowance."))

    if action.kind == "withdraw" and action.account == "lifetime_isa":
        charge = action.amount * _d(isa["lifetime_isa_withdrawal_charge"])
        alerts.append(Alert("warn", "LISA_WITHDRAWAL_CHARGE", f"Lifetime ISA withdrawals carry a charge of about "
                            f"{_gbp(charge)} unless it's for a first home, after 60, or terminal illness."))

    if action.kind == "transfer_out" and in_isa:
        alerts.append(Alert("warn", "ISA_TRANSFER", "Move an ISA only through the new provider's ISA transfer. "
                            "Withdrawing and paying in elsewhere loses the tax wrapper and uses new allowance."))

    if action.kind == "buy" and in_isa and action.asset in isa["ineligible_assets"]:
        alerts.append(Alert("stop", "ISA_INELIGIBLE", f"A {action.asset} can't be held in a Stocks ISA (B93)."))

    if not in_isa:
        alerts += _general(action, ytd, rules)

    order = {"stop": 0, "warn": 1, "info": 2}
    return sorted(alerts, key=lambda a: order[a.level])


def _general(action: Action, ytd: YearToDate, rules: dict) -> list[Alert]:
    """Capital gains and dividend lines, for an account outside the ISA."""
    cgt, div = rules["cgt"], rules["dividends"]
    out: list[Alert] = []
    window = dt.timedelta(days=cgt["bed_and_breakfast_days"])
    same = [t for t in ytd.general_trades if action.symbol and t.symbol == action.symbol]

    if action.kind == "sell":
        exempt = _d(cgt["annual_exempt_amount"])
        gains = ytd.general_gains + action.gain
        if gains > exempt:
            out.append(Alert("warn", "CGT_OVER_EXEMPT", f"Gains outside the ISA would reach {_gbp(gains)} this tax "
                             f"year, over the {_gbp(exempt)} exempt amount: CGT is due and a Self Assessment "
                             "return is needed."))
        proceeds = ytd.general_proceeds + action.amount
        if proceeds > _d(cgt["report_if_proceeds_over"]):
            out.append(Alert("warn", "SA_PROCEEDS", f"Sales outside the ISA would total {_gbp(proceeds)}, over "
                             f"{_gbp(_d(cgt['report_if_proceeds_over']))}: report them on a Self Assessment "
                             "return even if no tax is due."))
        if action.gain < 0:
            out.append(Alert("info", "LOSS_RECORD", f"A loss of {_gbp(-action.gain)} can offset other gains only if "
                             f"claimed on a return, and not if {action.symbol or 'it'} is bought back outside the "
                             f"ISA within {window.days} days."))
        if any(t.kind == "buy" and dt.timedelta(0) <= action.on - t.on <= window for t in same):
            out.append(Alert("info", "SHARE_MATCHING", "Bought within the last 30 days: HMRC matches this sale "
                             "with that purchase first (same-day and 30-day rules), not the average cost."))

    if action.kind == "buy":
        if any(t.kind == "sell" and dt.timedelta(0) <= action.on - t.on <= window for t in same):
            out.append(Alert("warn", "BED_AND_BREAKFAST", f"{action.symbol} was sold outside the ISA within the "
                             f"last {window.days} days. The sale is matched with this purchase, so its gain or "
                             "loss is worked out against this price instead."))
        elif any(t.kind == "buy" for t in same):
            out.append(Alert("info", "SECTION_104", f"{action.symbol} is already held: the cost joins one "
                             "average-cost pool (Section 104), which later gains are worked out from."))

    if action.kind == "dividend":
        total = ytd.general_dividends + action.amount
        if total > _d(div["self_assessment_over"]):
            out.append(Alert("warn", "SA_DIVIDENDS", f"Dividends outside the ISA would reach {_gbp(total)}: over "
                             f"{_gbp(_d(div['self_assessment_over']))} needs a Self Assessment return."))
        elif total > _d(div["allowance"]):
            out.append(Alert("warn", "DIVIDEND_OVER_ALLOWANCE", f"Dividends outside the ISA would reach "
                             f"{_gbp(total)}, over the {_gbp(_d(div['allowance']))} allowance: tax HMRC must be "
                             "told about by 5 October after the tax year."))
    return out


def heads_up(alerts: list[Alert]) -> str:
    """Alerts as text for a person, always ending with the disclaimer. Empty if nothing to say."""
    if not alerts:
        return ""
    lines = [f"[{a.level.upper()}] {a.message}" for a in alerts]
    return "Tax heads-up:\n" + "\n".join(lines) + "\n" + DISCLAIMER
