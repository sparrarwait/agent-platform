"""The backtest and paper venues (carried A4, decision B128).

Both fill market orders in full at the price their price source gives, so strategy code
runs unchanged against them and against Trading 212. The difference is where state lives:

- `BacktestVenue` keeps everything in memory and runs on a clock the replay supplies.
- `PaperVenue` keeps its account in a small SQLite file (A7), so a paper portfolio
  survives from one scheduled run to the next. Many can run side by side (B106), one
  file each.

Nothing here touches the network.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .venue import (
    AccountState,
    Capabilities,
    OrderRejected,
    OrderRequest,
    OrderType,
    Side,
    VenueError,
    VenueOrder,
)

PriceSource = Callable[[str], Decimal]
Clock = Callable[[], datetime]


def _utcnow() -> datetime:
    return datetime.now(UTC)


class SimulatedVenue:
    """Shared fill logic. Market orders only, filled whole, at the price source's price."""

    environment = "simulated"

    def __init__(
        self,
        *,
        cash: Decimal,
        prices: PriceSource,
        positions: Mapping[str, Decimal] | None = None,
        currency: str = "GBP",
        clock: Clock = _utcnow,
    ) -> None:
        if not isinstance(cash, Decimal) or cash < 0:
            raise ValueError("cash must be a non-negative Decimal")
        self._cash = cash
        self._positions: dict[str, Decimal] = dict(positions or {})
        self._currency = currency
        self._prices = prices
        self._clock = clock
        self._orders: list[VenueOrder] = []

    def capabilities(self) -> Capabilities:
        return Capabilities(
            supported_order_types=frozenset({OrderType.MARKET}),
            supports_resting_stops=False,
            fractional_quantities=True,
            places_orders=True,
        )

    def account(self) -> AccountState:
        return AccountState(self._currency, self._cash, dict(self._positions))

    def open_orders(self) -> list[VenueOrder]:
        return []  # every simulated order fills at once

    def order_history(self, since: datetime) -> list[VenueOrder]:
        return [o for o in self._orders if o.created_at >= since]

    def place_order(self, request: OrderRequest) -> VenueOrder:
        if request.type not in self.capabilities().supported_order_types:
            raise OrderRejected(f"{request.type} orders are not supported here")
        price = self._prices(request.symbol)
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            raise VenueError(f"no usable price for {request.symbol}: {price!r}")
        value = (price * request.quantity).quantize(Decimal("0.01"))
        held = self._positions.get(request.symbol, Decimal(0))
        if request.side is Side.BUY:
            if value > self._cash:
                raise OrderRejected(f"insufficient cash: need {value}, have {self._cash}")
            self._cash -= value
            self._positions[request.symbol] = held + request.quantity
        else:
            if request.quantity > held:
                raise OrderRejected(f"cannot sell {request.quantity} {request.symbol}, holding {held}")
            self._cash += value
            remaining = held - request.quantity
            if remaining:
                self._positions[request.symbol] = remaining
            else:
                self._positions.pop(request.symbol, None)
        order = VenueOrder(
            venue_order_id=f"{self.environment}-{len(self._orders) + 1}",
            symbol=request.symbol,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            filled_value=value,
            status="FILLED",
            created_at=self._clock(),
            open=False,
        )
        self._orders.append(order)
        self._saved()
        return order

    def _saved(self) -> None:
        """Hook for venues that persist state."""


class BacktestVenue(SimulatedVenue):
    """In memory, on the replay's clock. The price source is the next open (S9)."""

    environment = "backtest"


class PaperVenue(SimulatedVenue):
    """A paper portfolio that persists between runs in one SQLite file."""

    environment = "paper"

    def __init__(
        self,
        path: str | Path,
        *,
        prices: PriceSource,
        starting_cash: Decimal = Decimal("0"),
        currency: str = "GBP",
        clock: Clock = _utcnow,
    ) -> None:
        self._db = sqlite3.connect(str(path), isolation_level=None)
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK (id = 1), body TEXT NOT NULL) STRICT")
        row = self._db.execute("SELECT body FROM state WHERE id = 1").fetchone()
        super().__init__(cash=starting_cash, prices=prices, currency=currency, clock=clock)
        if row:
            self._load(json.loads(row[0]))
        else:
            self._saved()

    def close(self) -> None:
        self._db.close()

    def _load(self, body: dict) -> None:
        try:
            self._currency = body["currency"]
            self._cash = Decimal(body["cash"])
            self._positions = {s: Decimal(q) for s, q in body["positions"].items()}
            self._orders = [
                VenueOrder(
                    o["id"], o["symbol"], Side(o["side"]), Decimal(o["quantity"]),
                    Decimal(o["filled_quantity"]), Decimal(o["filled_value"]), o["status"],
                    datetime.fromisoformat(o["created_at"]), False,
                )
                for o in body["orders"]
            ]
        except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
            raise VenueError(f"paper state is unreadable: {exc}") from exc

    def _saved(self) -> None:
        body = {
            "currency": self._currency,
            "cash": str(self._cash),
            "positions": {s: str(q) for s, q in self._positions.items()},
            "orders": [
                {"id": o.venue_order_id, "symbol": o.symbol, "side": o.side.value,
                 "quantity": str(o.quantity), "filled_quantity": str(o.filled_quantity),
                 "filled_value": str(o.filled_value), "status": o.status,
                 "created_at": o.created_at.isoformat()}
                for o in self._orders
            ],
        }
        self._db.execute(
            "INSERT INTO state (id, body) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET body = excluded.body",
            (json.dumps(body, sort_keys=True),),
        )
