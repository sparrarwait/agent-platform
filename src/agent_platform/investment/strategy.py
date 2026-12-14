"""Strategies decide; they never branch on which venue they run against (A4, B128).

M0 runs `NullStrategy`, which deliberately does nothing, so that everything around the
decision (venues, the OrderGuard, reconciliation, the journal) is real before any decision
is. The screen, sizing and gate arrive in M2 (wave 6c).
"""

from __future__ import annotations

from typing import Protocol

from .venue import AccountState, Capabilities, OrderRequest


class Strategy(Protocol):
    name: str

    def decide(self, account: AccountState, capabilities: Capabilities) -> list[OrderRequest]: ...


class NullStrategy:
    name = "null"

    def decide(self, account: AccountState, capabilities: Capabilities) -> list[OrderRequest]:
        return []
