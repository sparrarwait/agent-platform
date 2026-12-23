"""The OrderGuard write-ahead log (carried C1, decision B129).

Trading 212 order placement is not idempotent and has no client order ID, so sending a
request twice can create two orders. Every order therefore goes:

    record order.intended  ->  submit  ->  record order.submitted (with the venue's ID)

The records are journal events (B39): append-only, hash-chained and committed with
`synchronous = FULL` before the request leaves, so a crash at any point leaves evidence.

At the start of every run `recover()` looks for an intent with no outcome. It checks the
venue's order history and open orders for exactly one unclaimed order that matches
(symbol, side, quantity, created after the intent). One match is recorded as resolved;
anything else is inconclusive and the run **halts for a human**. Nothing is ever retried
automatically, and no new order is submitted while any intent is open.

A person settles an inconclusive intent with `resolve_by_human`, which is journalled
under the operator's identity.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from agent_platform.journal import Event, Journal

from .venue import (
    OrderOutcomeUnknown,
    OrderRejected,
    OrderRequest,
    OrderType,
    Side,
    Venue,
    VenueOrder,
)

EXECUTION = "spiffe://platform/agent/execution"
OPERATOR = "spiffe://platform/system/operator"
INTENDED, SUBMITTED, REJECTED, RESOLVED = "order.intended", "order.submitted", "order.rejected", "order.resolved"
CLOCK_SKEW = timedelta(minutes=2)  # the venue's clock against ours


class HaltError(Exception):
    """The run must stop and do nothing more. Halting is always safe (A3, A6)."""


@dataclass(frozen=True)
class Intent:
    client_order_id: str
    run_id: str
    at: datetime
    request: OrderRequest


def client_order_id(run_id: str, environment: str, request: OrderRequest) -> str:
    """Deterministic, so the same run asking for the same order twice is caught."""
    material = "\x1f".join((run_id, environment, request.symbol, request.side.value,
                            format(request.quantity, "f"), request.type.value))
    return hashlib.sha256(material.encode()).hexdigest()[:24]


class OrderGuard:
    def __init__(self, journal: Journal, venue: Venue, *, actor: str = EXECUTION) -> None:
        self.journal = journal
        self.venue = venue
        self.actor = actor

    # --- reading the log ---------------------------------------------------------------

    def _events(self, *kinds: str, since: int = 0) -> list[Event]:
        """In order. Asked for by kind, so an agent never pulls the whole journal through the gateway."""
        return sorted((e for kind in kinds for e in self.journal.events(since=since, kind=kind)), key=lambda e: e.seq)

    def _records(self) -> tuple[dict[str, Intent], dict[str, dict], set[str]]:
        intents: dict[str, Intent] = {}
        outcomes: dict[str, dict] = {}
        claimed: set[str] = set()
        for event in self._events(INTENDED, SUBMITTED, REJECTED, RESOLVED):
            p = event.payload
            cid = p.get("client_order_id")
            if event.kind == INTENDED:
                intents[cid] = Intent(
                    cid, p["run_id"], datetime.fromisoformat(event.at),
                    OrderRequest(p["symbol"], Side(p["side"]), Decimal(p["quantity"]), OrderType(p["type"])),
                )
            else:
                outcomes[cid] = {"kind": event.kind, **p}
                if p.get("venue_order_id"):
                    claimed.add(p["venue_order_id"])
        return intents, outcomes, claimed

    def unresolved(self) -> list[Intent]:
        intents, outcomes, _ = self._records()
        return [i for cid, i in intents.items() if cid not in outcomes]

    def known_venue_order_ids(self) -> set[str]:
        return self._records()[2]

    def venue_order_ids_after(self, seq: int) -> set[str]:
        """Venue order IDs this guard recorded after journal event `seq`."""
        return {
            e.payload["venue_order_id"]
            for e in self._events(SUBMITTED, RESOLVED, since=seq)
            if e.payload.get("venue_order_id")
        }

    # --- placing -----------------------------------------------------------------------

    def submit(self, run_id: str, request: OrderRequest) -> VenueOrder | None:
        """Place one order through the write-ahead log. Returns None if the venue refused it."""
        intents, _, _ = self._records()
        open_intents = self.unresolved()
        if open_intents:
            raise HaltError(f"{len(open_intents)} order intent(s) unresolved; recover() first")
        caps = self.venue.capabilities()
        if not caps.places_orders:
            raise HaltError("this venue's key cannot place orders")
        if request.type not in caps.supported_order_types:
            raise HaltError(f"{request.type} orders are not supported by this venue")
        cid = client_order_id(run_id, self.venue.environment, request)
        if cid in intents:
            raise HaltError(f"order {cid} was already attempted in run {run_id}; never twice")

        self.journal.append(self.actor, INTENDED, {
            "client_order_id": cid, "run_id": run_id, "venue": self.venue.environment,
            "symbol": request.symbol, "side": request.side.value,
            "quantity": format(request.quantity, "f"), "type": request.type.value,
        })
        try:
            order = self.venue.place_order(request)
        except OrderRejected as exc:
            self.journal.append(self.actor, REJECTED, {"client_order_id": cid, "reason": str(exc)[:500]})
            return None
        except OrderOutcomeUnknown as exc:
            raise HaltError(f"order {cid} outcome unknown ({exc}); the next run resolves it or halts") from exc
        except Exception as exc:
            raise HaltError(f"order {cid} failed unexpectedly ({exc}); left unresolved") from exc
        self.journal.append(self.actor, SUBMITTED, {
            "client_order_id": cid, "venue_order_id": order.venue_order_id, "status": order.status,
        })
        return order

    # --- recovering --------------------------------------------------------------------

    def recover(self) -> list[str]:
        """Resolve every open intent from the venue's records, or halt. Returns resolved IDs."""
        open_intents = self.unresolved()
        if not open_intents:
            return []
        earliest = min(i.at for i in open_intents) - CLOCK_SKEW
        seen = {o.venue_order_id: o for o in self.venue.order_history(earliest)}
        seen.update({o.venue_order_id: o for o in self.venue.open_orders()})
        claimed = self.known_venue_order_ids()

        plan: list[tuple[Intent, VenueOrder]] = []
        problems: list[str] = []
        for intent in open_intents:
            r = intent.request
            matches = [
                o for o in seen.values()
                if o.venue_order_id not in claimed
                and o.symbol == r.symbol and o.side is r.side and o.quantity == r.quantity
                and o.created_at >= intent.at - CLOCK_SKEW
            ]
            if len(matches) == 1:
                plan.append((intent, matches[0]))
                claimed.add(matches[0].venue_order_id)
            else:
                problems.append(f"{intent.client_order_id} ({r.side} {r.quantity} {r.symbol}): "
                                f"{len(matches)} matching venue orders")
        if problems:
            # Resolve nothing if anything is unclear: a person looks at the whole picture.
            raise HaltError("unresolved order intents need a person: " + "; ".join(problems))
        for intent, order in plan:
            self.journal.append(self.actor, RESOLVED, {
                "client_order_id": intent.client_order_id, "venue_order_id": order.venue_order_id,
                "status": order.status, "how": "history",
            })
        return [i.client_order_id for i, _ in plan]

    def resolve_by_human(self, client_id: str, venue_order_id: str | None, note: str,
                         *, actor: str = OPERATOR) -> None:
        """A person says what happened to an intent: placed as `venue_order_id`, or never placed."""
        if client_id not in {i.client_order_id for i in self.unresolved()}:
            raise HaltError(f"{client_id} is not an unresolved intent")
        if not note.strip():
            raise HaltError("say how you checked")
        self.journal.append(actor, RESOLVED, {
            "client_order_id": client_id, "venue_order_id": venue_order_id,
            "how": "human", "note": note[:500],
        })
