"""One `Venue` interface for backtest, paper and Trading 212 (carried A4, decision B128).

Strategy, risk and run code talk only to this interface. They ask a venue what it can do
(`capabilities()`) and never branch on which venue it is: `venue.environment == ...` is
refused by a test outside the venue implementations themselves.

Money and quantities are `Decimal` everywhere (A8): floats drift over months and break
reconciliation. Every malformed answer from a venue raises `VenueError`, which halts the
run (A6, fail closed).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Protocol, runtime_checkable


class VenueError(Exception):
    """The venue answered something we can't trust. The run halts."""


class OrderRejected(VenueError):
    """The venue definitely refused the order: nothing was placed."""


class OrderOutcomeUnknown(VenueError):
    """The order may or may not have been placed (timeout, dropped connection, 5xx).

    Trading 212 order placement is not idempotent (C1), so this is never retried. The
    OrderGuard leaves the intent open, and the next run resolves it from order history or
    halts for a human.
    """


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"
    STOP_LIMIT = "STOP_LIMIT"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


def to_decimal(value: object, what: str) -> Decimal:
    """Parse a venue number into a finite Decimal, or raise VenueError. Never via float."""
    if isinstance(value, bool) or value is None:
        raise VenueError(f"{what}: expected a number, got {value!r}")
    if isinstance(value, float):
        raise VenueError(f"{what}: got a float; parse venue JSON with Decimal")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise VenueError(f"{what}: not a number: {value!r}") from exc
    if not result.is_finite():
        raise VenueError(f"{what}: not finite: {value!r}")
    return result


@dataclass(frozen=True)
class Capabilities:
    """What a venue supports. Code asks; it never assumes from the venue's name."""

    supported_order_types: frozenset[OrderType]
    supports_resting_stops: bool
    fractional_quantities: bool
    places_orders: bool  # False while the key is read-only (Trading 212 until M2)


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: Side
    quantity: Decimal
    type: OrderType = OrderType.MARKET

    def __post_init__(self) -> None:
        if not isinstance(self.quantity, Decimal) or not self.quantity.is_finite() or self.quantity <= 0:
            raise ValueError(f"quantity must be a positive Decimal, got {self.quantity!r}")
        if not self.symbol or not isinstance(self.symbol, str):
            raise ValueError("symbol must be a non-empty string")


@dataclass(frozen=True)
class VenueOrder:
    venue_order_id: str
    symbol: str
    side: Side
    quantity: Decimal
    filled_quantity: Decimal
    filled_value: Decimal  # in the account currency; zero until something fills
    status: str
    created_at: datetime
    open: bool


@dataclass(frozen=True)
class AccountState:
    currency: str
    cash: Decimal
    positions: Mapping[str, Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Zero positions are noise: a closed position and an absent one are the same.
        object.__setattr__(self, "positions", {s: q for s, q in sorted(self.positions.items()) if q != 0})


@runtime_checkable
class Venue(Protocol):
    environment: str  # "backtest", "paper" or "demo": for the journal, never for branching

    def capabilities(self) -> Capabilities: ...

    def account(self) -> AccountState: ...

    def open_orders(self) -> list[VenueOrder]: ...

    def order_history(self, since: datetime) -> list[VenueOrder]: ...

    def place_order(self, request: OrderRequest) -> VenueOrder: ...
