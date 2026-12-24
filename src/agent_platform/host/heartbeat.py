"""Heartbeat from the Mac to the watchman's dead-man's switch (decisions B9, B41, B142).

Runs every 60 seconds as the platform user. It reports four facts and nothing else:
the time, whether last night's attestation passed, the journal's head sequence, and which
of Prometheus and Alertmanager isn't working. The watchman alerts when beats stop for 5
minutes, when attestation fails, when the journal's sequence goes backwards (a restored or
replaced journal), or when the Mac's own alerting has been down for 5 minutes.

Alerting is proved end to end rather than by asking each service if it is up: Prometheus
always fires one alert, Watchdog, and it only reaches Alertmanager while Prometheus is
evaluating its rules and delivering what they find (B142).

    python3.12 -E -s -m agent_platform.host.heartbeat --url http://watchman:9101/heartbeat

Fail closed: if attestation results are missing, unreadable or older than 26 hours,
the beat says attest_passed=false rather than staying quiet about it.

With --textfile-dir it also leaves facts for the Mac's own Prometheus (B101, B102): when it
last tried and last succeeded in reaching the watchman, and whether the kill switch is
engaged. The Mac alerts when the watchman has been unreachable for 10 minutes. And how much
memory macOS has moved to and from swap, which node exporter gets wrong on a Mac.
Standard library only.
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import sqlite3
import subprocess
import sys
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.host import runs, textfile

ATTEST_JSON = Path("/var/log/agent-platform/attest-latest.json")
JOURNAL = Path("/Users/platform/data/journal/journal.db")
MAX_ATTEST_AGE = timedelta(hours=26)  # nightly at 02:30, plus slack
MAX_BODY = 4096
KILLSWITCH = Path("/Users/platform/appliance/state/killswitch/data.json")
PROMETHEUS_URL = "http://127.0.0.1:9090/-/healthy"
WATCHDOG_URL = "http://127.0.0.1:9093/api/v2/alerts?active=true&filter=alertname%3D%22Watchdog%22"
MAX_REPLY = 65536
ENGAGED_BY = re.compile(r"^[a-z0-9_-]{1,32}$")


def attest_passed(path: Path, now: datetime) -> bool:
    try:
        data = json.loads(path.read_text())
        at = datetime.fromisoformat(data["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if at.tzinfo is None or now - at > MAX_ATTEST_AGE or at > now + timedelta(minutes=5):
        return False
    return data.get("passed") is True


def journal_seq(path: Path) -> int:
    """Head sequence of the journal, read-only.

    A missing or unreadable journal reports 0. The watchman only accepts non-negative
    numbers (B45), and a journal that had events and now reads as 0 trips its
    "sequence went backwards" alert, so a lost or corrupted journal is still reported.
    """
    if not path.is_file():
        return 0
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return 0
    return int(row[0])


def get(url: str, timeout: float = 5.0) -> bytes:
    """GET a loopback URL. Anything but a complete 200 is an OSError."""
    parts = urllib.parse.urlsplit(url)
    conn = http.client.HTTPConnection(str(parts.hostname), parts.port, timeout=timeout)
    try:
        conn.request("GET", f"{parts.path}?{parts.query}" if parts.query else parts.path)
        response = conn.getresponse()
        body = response.read(MAX_REPLY + 1)
        if response.status != 200 or len(body) > MAX_REPLY:
            raise OSError(f"unusable answer (HTTP {response.status})")
        return body
    except http.client.HTTPException as exc:
        raise OSError(type(exc).__name__) from exc
    finally:
        conn.close()


def alerting_down(prometheus_url: str = PROMETHEUS_URL, watchdog_url: str = WATCHDOG_URL) -> list[str]:
    """Which of the Mac's alerting services isn't doing its job. Unreadable counts as down."""
    down = []
    try:
        get(prometheus_url)
    except OSError:
        down.append("prometheus")
    try:
        alerts = json.loads(get(watchdog_url))
        if not isinstance(alerts, list):
            raise ValueError("expected a list of alerts")
    except (OSError, ValueError):
        return [*down, "alertmanager"]
    # Alertmanager answers but has no Watchdog: Prometheus is up and not delivering.
    return down if alerts else ["prometheus"]


def build(now: datetime, attest_path: Path = ATTEST_JSON, journal_path: Path = JOURNAL) -> dict[str, Any]:
    return {
        "host": "mac",
        "at": now.isoformat(timespec="seconds"),
        "attest_passed": attest_passed(attest_path, now),
        "journal_seq": journal_seq(journal_path),
        "alerting_down": alerting_down(),
    }


def encode(beat: dict[str, Any]) -> bytes:
    body = json.dumps(beat, separators=(",", ":")).encode()
    if len(body) > MAX_BODY:
        raise ValueError("heartbeat body too large")
    return body


def send(url: str, body: bytes, timeout: float = 10.0) -> int:
    """POST the beat with http.client: no redirects, no proxies, no other URL schemes.

    Plain HTTP is acceptable on the tailnet, where WireGuard already encrypts and
    authenticates both ends (B4).
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("heartbeat URL must be http(s)://host[:port]/path")
    conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("POST", parts.path or "/", body=body, headers={"Content-Type": "application/json"})
        return conn.getresponse().status
    finally:
        conn.close()


def deliver(url: str, beat: dict[str, Any]) -> int:
    """Send the beat. A watchman built before B142 refuses the alerting field with a 400, and
    then the beat goes again without it: a missing extra must not look like a dead Mac."""
    status = send(url, encode(beat))
    if status == 400 and "alerting_down" in beat:
        print("the watchman doesn't accept alerting_down yet: rebuild it (B142)", file=sys.stderr)
        status = send(url, encode({k: v for k, v in beat.items() if k != "alerting_down"}))
    return status


def killswitch_state(path: Path) -> tuple[bool, str]:
    """Engaged, and who engaged it. Mirrors the policy: anything but an explicit false is engaged."""
    try:
        data = json.loads(path.read_text())
        engaged = data["engaged"] is not False
    except (OSError, ValueError, KeyError, TypeError):
        return True, "unknown"
    by = data.get("by") if isinstance(data, dict) else None
    return engaged, by if isinstance(by, str) and ENGAGED_BY.match(by) else "unknown"


def swap_moved(vm_stat: str) -> dict[str, int]:
    """Bytes read from and written to swap since the Mac started, from `vm_stat`'s output.

    Node exporter's node_memory_swapped_{in,out}_bytes_total can't be used: on a Mac they count
    every page read from disk, ordinary files included.
    """
    size = re.search(r"page size of (\d+) bytes", vm_stat)
    pages = {way: re.search(rf"^{name}:\s+(\d+)\.?$", vm_stat, re.MULTILINE)
             for way, name in (("in", "Swapins"), ("out", "Swapouts"))}
    if size is None or None in pages.values():
        raise ValueError("vm_stat's output has changed")
    return {way: int(found[1]) * int(size[1]) for way, found in pages.items()}


def record_swap(directory: Path, command: str = "/usr/bin/vm_stat") -> None:
    try:
        out = subprocess.run([command], capture_output=True, text=True, timeout=10, check=True).stdout  # noqa: S603
        moved = swap_moved(out)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # An old figure would look like a Mac that never swaps. With none, MemoryPressure fires.
        (directory / "swap.prom").unlink(missing_ok=True)
        print(f"swap not measured: {exc}", file=sys.stderr)
        return
    textfile.write(directory, "swap.prom", [textfile.Gauge(
        "platform_mac_swap_moved_bytes", "Memory moved to or from swap since the Mac started.", float(n), {"way": way})
        for way, n in moved.items()])


def record(directory: Path, now: datetime, delivered: bool, killswitch_path: Path = KILLSWITCH) -> None:
    """Leave the beat's outcome and the kill switch's state for node exporter."""
    ts = now.timestamp()
    textfile.write(directory, "heartbeat_attempt.prom", [textfile.Gauge(
        "platform_heartbeat_last_attempt_timestamp_seconds", "When the Mac last tried to reach the watchman.", ts)])
    if delivered:
        # Its own file, so a failed beat leaves the last success in place.
        textfile.write(directory, "heartbeat_success.prom", [textfile.Gauge(
            "platform_heartbeat_last_success_timestamp_seconds", "When the watchman last accepted a beat.", ts)])
    engaged, by = killswitch_state(killswitch_path)
    textfile.write(directory, "killswitch.prom", [textfile.Gauge(
        "platform_killswitch_engaged", "1 while the kill switch is engaged (B7).", 1.0 if engaged else 0.0, {"by": by})])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.heartbeat")
    parser.add_argument("--url", required=True)
    parser.add_argument("--dry-run", action="store_true", help="print the beat instead of sending it")
    parser.add_argument("--textfile-dir", type=Path, default=None,
                        help="node exporter's textfile directory, for the Mac's own alerts")
    parser.add_argument("--killswitch", type=Path, default=KILLSWITCH)
    args = parser.parse_args(argv)

    now = datetime.now(UTC)
    beat = build(now)
    if args.dry_run:
        print(encode(beat).decode())
        return 0
    try:
        status = deliver(args.url, beat)
        delivered = 200 <= status < 300
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # Not sending is itself the signal: the watchman alerts on silence.
        print(f"heartbeat not delivered: {exc}", file=sys.stderr)
        delivered = False
    if args.textfile_dir is not None:
        try:
            record(args.textfile_dir, now, delivered, args.killswitch)
            record_swap(args.textfile_dir)
        except (OSError, ValueError) as exc:
            # A stale textfile is visible to Prometheus; never let it stop the beat.
            print(f"textfile not written: {exc}", file=sys.stderr)
    return 0 if delivered else 1


if __name__ == "__main__":
    sys.exit(runs.measured("heartbeat", main))
