"""Heartbeat from the Mac to the watchman's dead-man's switch (decisions B9, B41).

Runs every 60 seconds as the platform user. It reports three facts and nothing else:
the time, whether last night's attestation passed, and the journal's head sequence.
The watchman alerts when beats stop for 5 minutes, when attestation fails, or when the
journal's sequence goes backwards (a restored or replaced journal).

    python3.12 -E -s -m agent_platform.host.heartbeat --url http://watchman:9101/heartbeat

Fail closed: if attestation results are missing, unreadable or older than 26 hours,
the beat says attest_passed=false rather than staying quiet about it.
Standard library only.
"""

from __future__ import annotations

import argparse
import http.client
import json
import sqlite3
import sys
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ATTEST_JSON = Path("/var/log/agent-platform/attest-latest.json")
JOURNAL = Path("/Users/platform/data/journal/journal.db")
MAX_ATTEST_AGE = timedelta(hours=26)  # nightly at 02:30, plus slack
MAX_BODY = 4096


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


def build(now: datetime, attest_path: Path = ATTEST_JSON, journal_path: Path = JOURNAL) -> dict[str, Any]:
    return {
        "host": "mac",
        "at": now.isoformat(timespec="seconds"),
        "attest_passed": attest_passed(attest_path, now),
        "journal_seq": journal_seq(journal_path),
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.heartbeat")
    parser.add_argument("--url", required=True)
    parser.add_argument("--dry-run", action="store_true", help="print the beat instead of sending it")
    args = parser.parse_args(argv)

    body = encode(build(datetime.now(UTC)))
    if args.dry_run:
        print(body.decode())
        return 0
    try:
        status = send(args.url, body)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # Not sending is itself the signal: the watchman alerts on silence.
        print(f"heartbeat not delivered: {exc}", file=sys.stderr)
        return 1
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
