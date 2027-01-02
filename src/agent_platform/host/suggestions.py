"""What the scouts suggest, gathered into one file for the app (decision B385). Code only: no model.

The Today screen's job writes it beside its own file. Every word came from a scout, which read strangers'
pages, so the app shows it as text and does nothing with it until Chris picks one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform.journal import Event, Journal

UK = ZoneInfo("Europe/London")
AGENT = "spiffe://platform/agent/"
MOST = 20  # for each scout, the newest first


def _made(scout: str, title: Any, why: Any, source: Any, url: Any, event: Event, decision: Any = "") -> dict[str, str] | None:
    if not all(isinstance(v, str) for v in (title, why, source, url, decision)) or not title.strip():
        return None
    return {"id": "s-" + hashlib.sha256(f"{scout}|{url}|{title}".encode()).hexdigest()[:12], "agent": scout,
            "title": title[:200], "why": why[:500], "source": source[:80], "url": url[:300], "decision": decision[:10],
            "date": datetime.fromisoformat(event.at).astimezone(UK).date().isoformat()}


def _events(journal: Journal, scout: str, kind: str) -> list[Event]:
    return [e for e in journal.events(kind=kind) if e.actor == AGENT + scout]


def _crazy_dave(journal: Journal) -> Iterator[dict[str, str] | None]:
    for e in reversed(_events(journal, "crazy-dave", "crazy_dave.idea")):
        p = e.payload
        yield _made("crazy-dave", p.get("rule"), p.get("why"), p.get("source"), p.get("url"), e)


def _architecture(journal: Journal) -> Iterator[dict[str, str] | None]:
    for e in reversed(_events(journal, "architecture-scout", "architecture_scout.report")):
        for p in e.payload.get("suggestions", []):
            if p.get("verdict") in ("add", "replace"):  # "already have it" and "not for us" ask nothing of him
                yield _made("architecture-scout", p.get("title"), p.get("why"), p.get("source"), p.get("url"), e, p.get("decision"))


def _model(journal: Journal) -> Iterator[dict[str, str] | None]:
    reports = _events(journal, "model-scout", "model_scout.report")
    for e in reports[-1:]:  # a model picked before and not since is no longer suggested
        for p in e.payload.get("candidates", []):
            if p.get("picked") and isinstance(p.get("model"), str):
                yield _made("model-scout", f"Try the model {p['model'].split('/')[-1]}", p.get("why"), "Hugging Face", p.get("url"), e)


def gather(journal: Journal) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    for scout in (_crazy_dave, _architecture, _model):
        mine: dict[str, dict[str, str]] = {}
        for made in scout(journal):
            if made and len(mine) < MOST:
                mine.setdefault(made["id"], made)
        found.extend(mine.values())
    return found
