"""The Trading 212 demo venue (carried A4, decision B128).

Demo only: the base URL is fixed to `demo.trading212.com` and there is no way to pass
another. No live key exists before M4 (B95, section 3 of the investment reference), so no
live code path exists either. The key could place practice orders, but none are until M2 (B162): `place_order` is refused
unless the caller says the key may place orders.

Facts this adapter is built on (Trading 212 public API v0, checked 14 Dec 2026):

- HTTP Basic with the API key and secret, which `secrets.fetch` delivers to
  `<agents>/execution/secrets/t212.json` from Vault (X6).
- `GET /equity/account/summary` (1 per 5 s), `GET /equity/positions` (1 per s),
  `GET /equity/orders` (open orders), `GET /equity/history/orders` (20 a minute,
  cursor-paginated through `nextPagePath`), `POST /equity/orders/market` with a negative
  quantity for a sell.
- Order placement is not idempotent and has no client order ID (C1). A placement that
  might have reached the venue raises `OrderOutcomeUnknown` and is never retried.
- Rate limits are per account, so calls are spaced per endpoint rather than retried.

Traffic leaves through the appliance and the watchman's broker proxy (B38): the transport
tunnels through `HTTPS_PROXY`, which the execution agent's container sets, and speaks TLS
to the demo host end to end. Once the gateway makes the calls itself (B163), `through_gateway`
is used instead: no key here, and the gateway adds it.
"""

from __future__ import annotations

import base64
import json
import time
import http.client
import os
import ssl
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from .venue import (
    AccountState,
    Capabilities,
    OrderOutcomeUnknown,
    OrderRejected,
    OrderRequest,
    OrderType,
    Side,
    VenueError,
    VenueOrder,
    to_decimal,
)

HOST = "https://demo.trading212.com"
API = "/api/v0"
HISTORY_PATH = f"{API}/equity/history/orders"
MAX_HISTORY_PAGES = 40  # 2,000 orders; at £30 a month the account will never get near it
OPEN_STATUSES = frozenset({"LOCAL", "UNCONFIRMED", "CONFIRMED", "NEW", "PARTIALLY_FILLED", "CANCELLING", "REPLACING"})

# Seconds between calls to each endpoint, from the published limits with a margin.
MIN_INTERVAL = {
    "summary": 5.5,
    "positions": 1.1,
    "orders": 5.5,
    "history": 3.1,
    "market": 1.3,
    "instruments": 51.0,
}

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


def https_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    """HTTPS to the demo host only. With `HTTPS_PROXY` set (the appliance's broker route),
    it sends CONNECT to the proxy and then speaks TLS to the demo host itself, verified
    against the host's name, so the proxy never sees the key."""
    if not url.startswith(HOST + "/"):
        raise VenueError(f"refusing a request outside {HOST}")
    host = urlsplit(HOST).hostname
    # Explicit verified TLS context, as in heartbeat.py. The Semgrep audit rule warns about
    # Python < 3.4.3 defaults; this runs on 3.12+ with certificate and hostname checks on.
    context = ssl.create_default_context()
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy:
        parts = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        if parts.scheme != "http" or not parts.hostname:
            raise VenueError("HTTPS_PROXY must be an http:// proxy address")
        conn = http.client.HTTPSConnection(  # nosemgrep: python.lang.security.audit.httpsconnection-detected.httpsconnection-detected
            parts.hostname, parts.port or 3128, timeout=30, context=context
        )
        conn.set_tunnel(host, 443)
    else:
        conn = http.client.HTTPSConnection(host, 443, timeout=30, context=context)  # nosemgrep: python.lang.security.audit.httpsconnection-detected.httpsconnection-detected
    try:
        conn.request(method, url[len(HOST):], body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _parse(body: bytes, what: str) -> Any:
    try:
        return json.loads(body, parse_float=Decimal, parse_int=Decimal)
    except ValueError as exc:
        raise VenueError(f"{what}: response is not JSON") from exc


def _time(value: object, what: str) -> datetime:
    if not isinstance(value, str):
        raise VenueError(f"{what}: expected a timestamp, got {value!r}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise VenueError(f"{what}: bad timestamp {value!r}") from exc
    if parsed.tzinfo is None:
        raise VenueError(f"{what}: timestamp has no time zone: {value!r}")
    return parsed


def _order(raw: object, fill: object = None) -> VenueOrder:
    if not isinstance(raw, dict):
        raise VenueError(f"order is not an object: {raw!r}")
    try:
        side = Side(raw["side"])
        status = str(raw["status"])
        oid = raw["id"]
        ticker = raw["ticker"]
    except (KeyError, ValueError) as exc:
        raise VenueError(f"order is missing or has a bad field: {exc}") from exc
    if not isinstance(ticker, str) or not ticker:
        raise VenueError(f"order {oid}: bad ticker {ticker!r}")
    filled_value = raw.get("filledValue")
    if filled_value is None and isinstance(fill, dict) and isinstance(fill.get("walletImpact"), dict):
        filled_value = fill["walletImpact"].get("netValue")
    return VenueOrder(
        venue_order_id=str(to_decimal(oid, "order id")),
        symbol=ticker,
        side=side,
        quantity=abs(to_decimal(raw.get("quantity", 0), f"order {oid} quantity")),
        filled_quantity=abs(to_decimal(raw.get("filledQuantity") or 0, f"order {oid} filledQuantity")),
        filled_value=abs(to_decimal(filled_value or 0, f"order {oid} filledValue")),
        status=status,
        created_at=_time(raw.get("createdAt"), f"order {oid} createdAt"),
        open=status in OPEN_STATUSES,
    )


class Trading212Demo:
    environment = "demo"

    def __init__(
        self,
        api_key: str | None,
        api_secret: str | None,
        *,
        orders_enabled: bool = False,
        transport: Transport = https_transport,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._headers = {"Accept": "application/json"}
        if not (api_key is None and api_secret is None):  # both None: the gateway adds the key
            if not api_key or not api_secret:
                raise VenueError("Trading 212 demo needs an API key and secret")
            token = base64.b64encode(f"{api_key}:{api_secret}".encode()).decode()
            self._headers["Authorization"] = f"Basic {token}"
        self._orders_enabled = orders_enabled
        self._transport = transport
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_call: dict[str, float] = {}

    @classmethod
    def from_secret_file(cls, path: str | Path, **kwargs: Any) -> Trading212Demo:
        """Read the file `secrets.fetch` delivers: {"api_key": ..., "api_secret": ...}."""
        try:
            data = json.loads(Path(path).read_text())
            return cls(data["api_key"], data["api_secret"], **kwargs)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise VenueError(f"cannot read the Trading 212 demo secret: {type(exc).__name__}") from None

    @classmethod
    def through_gateway(cls, transport: Transport, **kwargs: Any) -> Trading212Demo:
        """No key: the gateway checks each request and adds it (B163)."""
        return cls(None, None, transport=transport, **kwargs)

    # --- transport ---------------------------------------------------------------------

    def _call(self, endpoint: str, method: str, path: str, body: bytes | None = None) -> Any:
        if not path.startswith(API + "/"):
            raise VenueError(f"refusing a path outside the API: {path!r}")
        wait = MIN_INTERVAL[endpoint] - (self._monotonic() - self._last_call.get(endpoint, float("-inf")))
        if wait > 0:
            self._sleep(wait)
        self._last_call[endpoint] = self._monotonic()
        headers = dict(self._headers)
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            status, raw = self._transport(method, HOST + path, headers, body)
        except OSError as exc:
            if method == "POST":
                raise OrderOutcomeUnknown(f"{path}: connection failed after sending: {exc}") from exc
            raise VenueError(f"{path}: connection failed: {exc}") from exc
        if method == "POST" and status != 200:
            # 4xx means refused before anything was placed, except 408 (the request timed out
            # somewhere we can't see). Anything else might have created an order.
            if 400 <= status < 500 and status != 408:
                raise OrderRejected(f"{path}: HTTP {status}: {raw[:200]!r}")
            raise OrderOutcomeUnknown(f"{path}: HTTP {status}, the order may exist")
        if status != 200:
            raise VenueError(f"{path}: HTTP {status}")
        return _parse(raw, path)

    # --- the Venue interface -----------------------------------------------------------

    def capabilities(self) -> Capabilities:
        # Demo accepts more order types than live has (C4); M0 to M2 use market orders only.
        # Resting stops stay false until one tiny live order proves C2 (before M4).
        return Capabilities(
            supported_order_types=frozenset({OrderType.MARKET}),
            supports_resting_stops=False,
            fractional_quantities=True,
            places_orders=self._orders_enabled,
        )

    def account(self) -> AccountState:
        summary = self._call("summary", "GET", f"{API}/equity/account/summary")
        positions = self._call("positions", "GET", f"{API}/equity/positions")
        if not isinstance(summary, dict) or not isinstance(summary.get("cash"), dict):
            raise VenueError("account summary has no cash object")
        currency = summary.get("currency")
        if not isinstance(currency, str) or len(currency) != 3:
            raise VenueError(f"account summary has a bad currency: {currency!r}")
        cash_obj = summary["cash"]
        cash = sum(
            (to_decimal(cash_obj.get(k, 0), f"cash.{k}") for k in ("availableToTrade", "reservedForOrders", "inPies")),
            Decimal(0),
        )
        if not isinstance(positions, list):
            raise VenueError("positions is not a list")
        held: dict[str, Decimal] = {}
        for p in positions:
            if not isinstance(p, dict) or not isinstance(p.get("instrument"), dict):
                raise VenueError(f"position has no instrument: {p!r}")
            ticker = p["instrument"].get("ticker")
            if not isinstance(ticker, str) or not ticker:
                raise VenueError(f"position has a bad ticker: {ticker!r}")
            if ticker in held:
                raise VenueError(f"position {ticker} is listed twice")
            held[ticker] = to_decimal(p.get("quantity"), f"position {ticker} quantity")
        return AccountState(currency, cash, held)

    def instruments(self) -> list[dict[str, Any]]:
        """Every share Trading 212 offers. Not part of `Venue`, and not one of the gateway's reads."""
        raw = self._call("instruments", "GET", f"{API}/equity/metadata/instruments")
        if not isinstance(raw, list) or not all(isinstance(i, dict) for i in raw):
            raise VenueError("instruments is not a list")
        return raw

    def open_orders(self) -> list[VenueOrder]:
        raw = self._call("orders", "GET", f"{API}/equity/orders")
        if not isinstance(raw, list):
            raise VenueError("open orders is not a list")
        return [_order(o) for o in raw]

    def order_history(self, since: datetime) -> list[VenueOrder]:
        path = HISTORY_PATH + "?" + urlencode({"limit": 50})
        found: list[VenueOrder] = []
        for _ in range(MAX_HISTORY_PAGES):
            page = self._call("history", "GET", path)
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise VenueError("order history page has no items list")
            for item in page["items"]:
                if not isinstance(item, dict):
                    raise VenueError("order history item is not an object")
                order = _order(item.get("order"), item.get("fill"))
                if order.created_at >= since:
                    found.append(order)
            nxt = page.get("nextPagePath")
            if nxt is None:
                return found
            if not isinstance(nxt, str) or not nxt.startswith(HISTORY_PATH):
                raise VenueError(f"unexpected nextPagePath {nxt!r}")
            path = nxt
        raise VenueError(f"order history is longer than {MAX_HISTORY_PAGES} pages; can't be sure it was all read")

    def place_order(self, request: OrderRequest) -> VenueOrder:
        if not self._orders_enabled:
            raise OrderRejected("no orders are placed on Trading 212 demo until M2 (B162)")
        if request.type is not OrderType.MARKET:
            raise OrderRejected(f"{request.type} orders are not supported here")
        quantity = request.quantity if request.side is Side.BUY else -request.quantity
        # The quantity goes out as an exact JSON number, never through float (A8). The gateway
        # accepts an order written this way only (appliance.render.BROKER_ORDER_BODY).
        body = '{"extendedHours":false,"quantity":%s,"ticker":%s}' % (format(quantity, "f"), json.dumps(request.symbol))
        raw = self._call("market", "POST", f"{API}/equity/orders/market", body.encode())
        try:
            return _order(raw)
        except VenueError as exc:
            # The venue accepted something, but we can't read what: treat as unknown.
            raise OrderOutcomeUnknown(f"order accepted but the answer is unreadable: {exc}") from exc
