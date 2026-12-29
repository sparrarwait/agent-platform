"""Dead-man's switch for the Mac, run on the watchman (decision B45).

The Mac POSTs a heartbeat every 60 seconds to http://<watchman tailnet IP>:9101/heartbeat:

    {"host": "mac", "at": "2026-12-06T22:00:00Z", "attest_passed": true, "journal_seq": 1234,
     "alerting_down": []}

Telegram alerts fire once per change of state, with a recovery message when it clears:

- silence: no valid heartbeat for 5 minutes (also from service start)
- attestation: attest_passed is false
- journal: journal_seq is lower than the highest seen (the record went backwards)
- alerting: alerting_down has named Prometheus or Alertmanager for 5 minutes, so the Mac
  can't send its own alerts (B142). A beat without the field says nothing either way.

Standard library only, so the watchman needs nothing from PyPI to run it.
Configuration (environment):
    HEARTBEAT_BIND         address to listen on (the tailnet IP); required
    HEARTBEAT_PORT         default 9101
    HEARTBEAT_SILENCE_S    default 300
    CREDENTIALS_DIRECTORY  set by systemd LoadCredential; holds "telegram" as
                           JSON {"token": "...", "chat_id": "..."}
    STATE_DIRECTORY        set by systemd StateDirectory; keeps the highest journal
                           position seen, so a restart doesn't forget it (B311)
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import ssl
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 4096
FIELDS = {"host", "at", "attest_passed", "journal_seq"}
ALERTING = ("prometheus", "alertmanager")
log = logging.getLogger("heartbeat")


class InvalidHeartbeat(ValueError):
    pass


@dataclass(frozen=True)
class Heartbeat:
    host: str
    at: datetime
    attest_passed: bool
    journal_seq: int
    alerting_down: tuple[str, ...] | None = None  # None: the Mac didn't say


def parse(body: bytes) -> Heartbeat:
    """Validate a heartbeat body strictly; anything unexpected is rejected."""
    if len(body) > MAX_BODY:
        raise InvalidHeartbeat("body too large")
    try:
        data = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidHeartbeat("not JSON") from exc
    if not isinstance(data, dict) or set(data) - {"alerting_down"} != FIELDS:
        raise InvalidHeartbeat("unexpected or missing fields")
    if data["host"] != "mac":
        raise InvalidHeartbeat("unknown host")
    if not isinstance(data["attest_passed"], bool):
        raise InvalidHeartbeat("attest_passed must be a boolean")
    seq = data["journal_seq"]
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise InvalidHeartbeat("journal_seq must be a non-negative integer")
    try:
        at = datetime.fromisoformat(str(data["at"]))
    except ValueError as exc:
        raise InvalidHeartbeat("at must be ISO 8601") from exc
    if at.tzinfo is None:
        raise InvalidHeartbeat("at must include a timezone")
    down = None
    if "alerting_down" in data:
        listed = data["alerting_down"]
        if not isinstance(listed, list) or any(name not in ALERTING for name in listed):
            raise InvalidHeartbeat("alerting_down must list known services")
        down = tuple(name for name in ALERTING if name in listed)
    return Heartbeat(data["host"], at, data["attest_passed"], seq, down)


@dataclass
class Monitor:
    """Turns heartbeats and the passage of time into state-change alerts."""

    silence_after: float
    started: float
    last_seen: float | None = None
    max_seq: int | None = None
    silent: bool = False
    attest_failing: bool = False
    seq_backwards: bool = False
    alerting_down_since: float | None = None
    alerting_failing: bool = False
    state: Path | None = None  # where max_seq is kept
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if self.state is not None:
            try:
                self.max_seq = int(self.state.read_text())
            except (OSError, ValueError):
                log.info("no journal position kept from before")

    def _keep(self, seq: int) -> None:
        if seq != self.max_seq and self.state is not None:
            try:
                self.state.write_text(str(seq))
            except OSError as exc:  # never let this stop the monitor
                log.error("couldn't keep the journal position: %s", type(exc).__name__)
        self.max_seq = seq

    def receive(self, hb: Heartbeat, now: float) -> list[str]:
        alerts: list[str] = []
        with self.lock:
            self.last_seen = now
            if self.silent:
                self.silent = False
                # Coming back from a restart: give Prometheus the full wait again.
                self.alerting_down_since = None
                alerts.append("RECOVERED: Mac heartbeat resumed.")

            if not hb.attest_passed and not self.attest_failing:
                self.attest_failing = True
                alerts.append(
                    "ALERT: Mac attestation failed. A hardening check has drifted."
                )
            elif hb.attest_passed and self.attest_failing:
                self.attest_failing = False
                alerts.append("RECOVERED: Mac attestation is passing again.")

            if self.max_seq is not None and hb.journal_seq < self.max_seq:
                if not self.seq_backwards:
                    self.seq_backwards = True
                    alerts.append(
                        f"ALERT: journal sequence went backwards ({hb.journal_seq} after "
                        f"{self.max_seq}). The record may have been restored or altered."
                    )
            else:
                if self.seq_backwards:
                    self.seq_backwards = False
                    alerts.append("RECOVERED: journal sequence has caught up.")
                self._keep(hb.journal_seq)

            if hb.alerting_down:
                if self.alerting_down_since is None:
                    self.alerting_down_since = now
                waited = now - self.alerting_down_since
                if not self.alerting_failing and waited >= self.silence_after:
                    self.alerting_failing = True
                    names = " and ".join(n.capitalize() for n in hb.alerting_down)
                    alerts.append(
                        f"ALERT: the Mac can't send its own alerts. Not working: {names}."
                    )
            elif hb.alerting_down is not None:
                self.alerting_down_since = None
                if self.alerting_failing:
                    self.alerting_failing = False
                    alerts.append("RECOVERED: the Mac's own alerting works again.")
        return alerts

    def tick(self, now: float) -> list[str]:
        with self.lock:
            reference = self.last_seen if self.last_seen is not None else self.started
            if not self.silent and now - reference >= self.silence_after:
                self.silent = True
                minutes = int(self.silence_after // 60)
                return [f"ALERT: no heartbeat from the Mac for {minutes} minutes."]
        return []


def telegram_sender(token: str, chat_id: str) -> Callable[..., None]:
    """Send alerts with a direct HTTPS connection to Telegram (no urllib.request, so no
    other URL schemes are reachable)."""
    if not token.replace(":", "").replace("_", "").replace("-", "").isalnum():
        raise ValueError("Telegram token has unexpected characters")
    path = f"/bot{token}/sendMessage"

    def send(text: str, quiet: bool = False) -> None:
        fields = {"chat_id": chat_id, "text": text}
        if quiet:
            fields["disable_notification"] = "true"  # arrives without a sound
        data = urllib.parse.urlencode(fields)
        # Explicit verified TLS context. The Semgrep audit rule below warns about
        # Python < 3.4.3 defaults; this runs on 3.12 with certificate checks on.
        conn = http.client.HTTPSConnection(  # nosemgrep: python.lang.security.audit.httpsconnection-detected.httpsconnection-detected
            "api.telegram.org", timeout=10, context=ssl.create_default_context()
        )
        try:
            conn.request(
                "POST",
                path,
                body=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            response = conn.getresponse()
            response.read()
            if response.status != 200:
                log.error("telegram returned HTTP %d", response.status)
        except OSError as exc:  # never let an alerting failure stop the monitor
            log.error("telegram send failed: %s", type(exc).__name__)
        finally:
            conn.close()

    return send


def make_handler(monitor: Monitor, notify: Callable[[str], None], clock=time.monotonic):
    class Handler(BaseHTTPRequestHandler):
        server_version = "heartbeat"
        sys_version = ""

        def _reply(self, code: int) -> None:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self) -> None:
            if self.path != "/heartbeat":
                return self._reply(404)
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._reply(411)
            if length > MAX_BODY or length < 0:
                return self._reply(413)
            try:
                hb = parse(self.rfile.read(length))
            except InvalidHeartbeat as exc:
                log.warning("rejected heartbeat: %s", exc)
                return self._reply(400)
            for alert in monitor.receive(hb, clock()):
                notify(alert)
            self._reply(204)

        def do_GET(self) -> None:
            self._reply(405)

        def log_message(self, fmt: str, *args) -> None:
            log.debug(fmt, *args)

    return Handler


def load_telegram() -> Callable[..., None]:
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    if not creds:
        raise SystemExit(
            "CREDENTIALS_DIRECTORY not set: run under systemd with LoadCredential=telegram"
        )
    with open(os.path.join(creds, "telegram"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    return telegram_sender(cfg["token"], str(cfg["chat_id"]))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    bind = os.environ.get("HEARTBEAT_BIND")
    if not bind:
        raise SystemExit("HEARTBEAT_BIND is required (the watchman's tailnet address)")
    port = int(os.environ.get("HEARTBEAT_PORT", "9101"))
    kept = os.environ.get("STATE_DIRECTORY")
    monitor = Monitor(
        float(os.environ.get("HEARTBEAT_SILENCE_S", "300")), time.monotonic(),
        state=Path(kept) / "journal-seq" if kept else None,
    )
    notify = load_telegram()

    def watch() -> None:
        while True:
            for alert in monitor.tick(time.monotonic()):
                notify(alert)
            time.sleep(15)

    threading.Thread(target=watch, daemon=True).start()
    server = ThreadingHTTPServer((bind, port), make_handler(monitor, notify))
    log.info("listening on %s:%d", bind, port)
    # It now restarts itself for updates, at night, so this one shouldn't wake anyone.
    notify("Watchman heartbeat monitor started.", quiet=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
