"""The Mac's side of the platform services (decisions B39, B48, B104, B150).

A small HTTP service on 127.0.0.1, run by the platform account, for the three things an agent
may ask the Mac itself to do. Agents reach it only through Envoy and OPA:

    GET  /platform/journal/events       read the journal (an agent with `journal-own`: its own events only)
    POST /platform/journal/events       add one event, under the agent's own name and kinds
    POST /platform/notes                send Chris a short Telegram note
    POST /platform/killswitch/engage    turn the kill switch on

There is no route that turns the kill switch off, and nothing here runs a command.

OPA has already checked each request, but any program on this Mac can open a loopback port, so
that isn't enough. Every request also carries the agent's own signature (B48), checked against
its one-hour certificate, today's intermediate, the pinned root and the registry. That is what
lets the journal say which agent wrote an event.

The journal is written here, on the Mac, because SQLite's write-ahead log can't be shared
across the VM's boundary. Notes go out through Alertmanager, which already holds the
Mac's Telegram bot (B99), so the bot's token keeps its one reader.

    python -m agent_platform.platformd --trust-dir ... --root-pub ... --registry ... \\
        --journal ... --killswitch ...
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import sqlite3
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.appliance import killswitch
from agent_platform.identity import registry as registry_mod
from agent_platform.identity.ca import Endorsement, IdentityError, TrustBundle
from agent_platform.identity.issuerd import load_pinned_root
from agent_platform.identity.requests import RequestVerifier
from agent_platform.journal import KIND, Journal, JournalError

HOST = "127.0.0.1"
PORT = 8100
MAX_BODY = 32_768
MAX_EVENTS = 200
MAX_ANSWER = 256_000
MAX_NOTE = 3_000  # Telegram allows 4,096 characters
MAX_REASON = 500
NOTE_LIFE = timedelta(minutes=10)
# Per agent, so a looping agent can't fill the journal or flood the phone (B120).
LIMITS = {"requests": (300, 60.0), "events": (60, 60.0), "notes": (10, 3600.0)}
# What an agent may write besides its own kinds (B161). The order.* kinds are added only while
# practice orders are switched on (B193): before that, one could only be a mistake or a lie.
EXTRA_KINDS = {"execution": frozenset({"investment.run", "reconcile.clean", "reconcile.halted"})}
ORDER_KINDS = {"execution": frozenset({"order.intended", "order.submitted", "order.rejected", "order.resolved"})}
CALLER = re.compile(r"spiffe://platform/agent/([a-z][a-z0-9-]{0,30})")
ALERT_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


class Refused(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._seen: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, agent: str, what: str) -> None:
        most, window = LIMITS[what]
        now = self._clock()
        with self._lock:
            seen = self._seen[(agent, what)]
            while seen and now - seen[0] > window:
                seen.popleft()
            if len(seen) >= most:
                raise Refused(429, f"more than {most} {what} in {window:.0f} seconds")
            seen.append(now)


def send_note(title: str, text: str, agent: str, now: datetime, port: int = 9093) -> None:
    """Hand a note to Alertmanager, whose `telegram-notes` receiver sends it once."""
    alert = [{
        "labels": {"alertname": "AgentNote", "tier": "note", "agent": agent,
                   "note": now.strftime("%Y%m%dT%H%M%S%fZ")},
        "annotations": {"summary": title, "description": text},
        "startsAt": now.isoformat(),
        "endsAt": (now + NOTE_LIFE).isoformat(),
    }]
    conn = http.client.HTTPConnection(HOST, port, timeout=5)
    try:
        conn.request("POST", "/api/v2/alerts", json.dumps(alert), {"Content-Type": "application/json"})
        status = conn.getresponse().status
    except (OSError, http.client.HTTPException) as exc:
        raise Refused(502, f"Alertmanager did not take the note: {type(exc).__name__}") from exc
    finally:
        conn.close()
    if status != 200:
        raise Refused(502, f"Alertmanager did not take the note: HTTP {status}")


def _text(data: dict[str, Any], key: str, most: int) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > most:
        raise Refused(400, f"{key} must be 1 to {most} characters")
    return value.strip()


def _own_kinds(agent: registry_mod.Agent) -> str:
    return f"{agent.name.replace('-', '_')}."


@dataclass
class Service:
    trust_dir: Path
    root_pub: Path
    registry_path: Path
    journal: Path
    killswitch_file: Path
    note: Callable[[str, str, str, datetime], None] = send_note
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    # How the pinned root is read. Only the sandpit, which has no security chip, reads another kind (B419).
    load_root: Callable[[Path], ec.EllipticCurvePublicKey] = load_pinned_root
    log: Callable[[str], None] = lambda line: print(line, flush=True)
    limiter: RateLimiter = field(default_factory=RateLimiter)
    _verifier: RequestVerifier | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def verifier(self) -> RequestVerifier:
        """Today's trust bundle and registry, read each time: both change under a running service.

        The nonces already seen are kept, or reloading would let a request be replayed.
        """
        current = self.trust_dir / "current"
        trust = TrustBundle(
            self.load_root(self.root_pub),
            x509.load_pem_x509_certificate((current / "intermediate.pem").read_bytes()),
            Endorsement.from_json((current / "endorsement.json").read_text()),
        )
        registry = registry_mod.load(self.registry_path)
        with self._lock:
            if self._verifier is None:
                self._verifier = RequestVerifier(trust, registry)
            else:
                self._verifier.trust, self._verifier.registry = trust, registry
            return self._verifier

    def handle(self, method: str, target: str, body: bytes, signature: str | None) -> dict[str, Any]:
        now = self.clock()
        parts = urllib.parse.urlsplit(target)
        try:
            agent = self.verifier().verify(signature, method, target, body, now)
        except (IdentityError, registry_mod.RegistryError, OSError, ValueError) as exc:
            raise Refused(401, str(exc) if isinstance(exc, IdentityError) else type(exc).__name__) from exc
        self.limiter.check(agent.name, "requests")
        service, action = {
            ("GET", "/platform/journal/events"): ("journal", self.read_events),
            ("POST", "/platform/journal/events"): ("journal", self.add_event),
            ("POST", "/platform/notes"): ("notes", self.post_note),
            ("POST", "/platform/killswitch/engage"): ("killswitch-engage", self.engage),
        }.get((method, parts.path), (None, None))
        if action is None:
            raise Refused(404, "no such service")
        own_only = service == "journal" and service not in agent.services and "journal-own" in agent.services
        if service not in agent.services and not own_only:  # OPA's rule again, for a request that didn't pass it
            raise Refused(403, f"{agent.name} may not use {service}")
        if method == "GET":
            data: Any = dict(urllib.parse.parse_qsl(parts.query))
            if own_only and not data.get("kind", "").startswith(_own_kinds(agent)):
                raise Refused(403, f"{agent.name} may only read {agent.name}.* events")
        else:
            try:
                data = json.loads(body)
            except ValueError as exc:
                raise Refused(400, "the body is not JSON") from exc
            if not isinstance(data, dict):
                raise Refused(400, "the body must be a JSON object")
        return action(agent, data, now)

    # --- the four services ------------------------------------------------------------------

    def read_events(self, agent: registry_mod.Agent, data: dict[str, Any], now: datetime) -> dict[str, Any]:
        """The newest events, oldest first. `kind` picks one kind, `since` a UTC time.

        With `after`, a sequence number, it is the oldest events after that one instead, so a
        caller that must see every event can page through them (B161).
        """
        try:
            after = int(data["after"]) if "after" in data else None
            limit = min(max(int(data.get("limit", 50)), 1), MAX_EVENTS)
            since = datetime.fromisoformat(data["since"]) if "since" in data else None
        except ValueError as exc:
            raise Refused(400, "limit and after must be numbers and since an ISO time") from exc
        if since is not None and since.tzinfo is None:
            raise Refused(400, "since needs a time zone")
        kind = data.get("kind")
        if kind is not None and not KIND.match(kind):
            raise Refused(400, "kind must be dotted lower_snake_case")
        matched = 0
        newest: deque[dict[str, Any]] = deque(maxlen=limit)
        with Journal(self.journal) as journal:
            for event in journal.events(since=after or 0, kind=kind):
                if since is not None and datetime.fromisoformat(event.at) < since:
                    continue
                matched += 1
                if after is not None and len(newest) == limit:
                    continue
                newest.append({"seq": event.seq, "at": event.at, "actor": event.actor,
                               "kind": event.kind, "payload": event.payload})
        while newest and len(json.dumps(list(newest))) > MAX_ANSWER:
            newest.popleft() if after is None else newest.pop()
        return {"events": list(newest), "left_out": matched - len(newest)}

    def _append(self, agent: registry_mod.Agent, kind: str, payload: dict[str, Any], now: datetime) -> int:
        try:
            with Journal(self.journal) as journal:
                event = journal.append(agent.spiffe_id("platform"), kind, payload,
                                       at=now.isoformat(timespec="microseconds"))
        except JournalError as exc:
            raise Refused(400, str(exc)) from exc
        except sqlite3.Error as exc:
            raise Refused(503, f"the journal did not take the event: {type(exc).__name__}") from exc
        # The log goes to Loki, which is how a digest can be read in Grafana (B103).
        self.log(json.dumps({"at": event.at, "agent": agent.name, "kind": kind, "seq": event.seq, **payload},
                            ensure_ascii=False))
        return event.seq

    def add_event(self, agent: registry_mod.Agent, data: dict[str, Any], now: datetime) -> dict[str, Any]:
        self.limiter.check(agent.name, "events")
        kind, payload = data.get("kind"), data.get("payload")
        # Its own kinds, and for execution its runs, reconciliations (B161) and, once they are
        # switched on, its orders (B193). No agent can write a kill switch event.
        allowed = EXTRA_KINDS.get(agent.name, frozenset())
        if self._verifier and self._verifier.registry.broker_gateway.orders_on:
            allowed |= ORDER_KINDS.get(agent.name, frozenset())
        if not isinstance(kind, str) or not (kind.startswith(_own_kinds(agent)) or kind in allowed):
            raise Refused(403, f"{agent.name} may not add this kind of event")
        if not isinstance(payload, dict) or {"at", "agent", "kind", "seq"} & set(payload):
            raise Refused(400, "payload must be an object without at, agent, kind or seq")
        return {"seq": self._append(agent, kind, payload, now)}

    def post_note(self, agent: registry_mod.Agent, data: dict[str, Any], now: datetime) -> dict[str, Any]:
        title, text = _text(data, "title", 200), _text(data, "text", MAX_NOTE)
        self.limiter.check(agent.name, "notes")
        self.note(title, text, agent.name, now)
        return {"sent": True}

    def engage(self, agent: registry_mod.Agent, data: dict[str, Any], now: datetime) -> dict[str, Any]:
        """Engage first, then record and tell. A failure to record never leaves traffic running."""
        alert, reason = data.get("alert"), _text(data, "reason", MAX_REASON)
        if not isinstance(alert, str) or not ALERT_NAME.match(alert):
            raise Refused(400, "alert must name the alert that led to this")
        killswitch.set_state(self.killswitch_file, engaged=True, by=agent.name)
        done: dict[str, Any] = {"engaged": True}
        try:
            done["seq"] = self._append(agent, "killswitch.engaged", {"alert": alert, "reason": reason}, now)
        except Refused as exc:
            done["journal_error"] = exc.reason
        try:
            self.note(f"{agent.name} engaged the kill switch",
                      f"Alert: {alert}\nWhy: {reason}\n\nAll agent traffic is refused until you turn it off.",
                      agent.name, now)
            done["told"] = True
        except Refused as exc:
            done["told"] = False
            self.log(json.dumps({"at": now.isoformat(), "error": f"kill switch note not sent: {exc.reason}"}))
        return done


def make_handler(service: Service) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a stalled caller can't hold a thread

        def _answer(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if self.headers.get("Transfer-Encoding") or not 0 <= length <= MAX_BODY:
                    raise Refused(413, f"send a Content-Length of at most {MAX_BODY}")
                result = service.handle(self.command, self.path, self.rfile.read(length),
                                        self.headers.get("X-Agent-Signature"))
                status, answer = 200, result
            except Refused as exc:
                status, answer = exc.status, {"error": exc.reason}
                # What the gateway says about the caller (B188). Another program on the Mac could write
                # this header, so it is for the log and never decides anything.
                caller = CALLER.fullmatch(self.headers.get("X-Agent-Id") or "")
                service.log(json.dumps({"at": service.clock().isoformat(), "refused": exc.reason, "status": status,
                                        "method": self.command, "path": self.path.split("?")[0][:100],
                                        "caller": caller[1] if caller else ""}))
            except Exception as exc:  # noqa: BLE001 - answer and carry on; never show details to the caller
                status, answer = 500, {"error": "internal error"}
                service.log(json.dumps({"at": service.clock().isoformat(), "error": f"{type(exc).__name__}: {exc}"}))
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            self.close_connection = True

        do_GET = do_POST = _answer  # noqa: N815 - the names http.server calls

        def log_message(self, format: str, *args: object) -> None:
            pass  # refusals and events are logged above

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.platformd", description=__doc__.splitlines()[0])
    for name in ("trust-dir", "root-pub", "registry", "journal", "killswitch"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args(argv)
    service = Service(args.trust_dir, args.root_pub, args.registry, args.journal, args.killswitch)
    ThreadingHTTPServer((HOST, PORT), make_handler(service)).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
