"""The journal: the platform's system of record, in SQLite on the Mac (decision B39).

Every agent action worth remembering (a decision, a trade proposal, an eval score, a
policy refusal) is appended as an event. The journal is:

- Append-only. SQLite triggers refuse UPDATE and DELETE, so history cannot be rewritten
  through the normal API.
- Tamper-evident. Each event stores the SHA-256 of its content and the previous event's
  hash. `verify()` recomputes the chain, so an edit made behind SQLite's back (or by
  dropping the triggers) is detected.
- Attributed. Each event names the agent identity that wrote it (the SPIFFE-style ID from
  the identity work, B6), and the appliance will only accept writes it can attribute.
- Exportable. `export_since(seq)` feeds the nightly one-way push to OCI's reporting
  database and the encrypted backup.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
GENESIS = "0" * 64
ACTOR = re.compile(r"^spiffe://platform/(agent|system)/[a-z0-9][a-z0-9-]{0,62}$")
KIND = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")

_SCHEMA = f"""
PRAGMA user_version = {SCHEMA_VERSION};

CREATE TABLE IF NOT EXISTS events (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    at        TEXT    NOT NULL,
    actor     TEXT    NOT NULL,
    kind      TEXT    NOT NULL,
    payload   TEXT    NOT NULL,
    prev_hash TEXT    NOT NULL,
    hash      TEXT    NOT NULL UNIQUE
) STRICT;

CREATE INDEX IF NOT EXISTS events_kind ON events(kind, seq);
CREATE INDEX IF NOT EXISTS events_actor ON events(actor, seq);

CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'journal is append-only'); END;

CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'journal is append-only'); END;
"""


class JournalError(Exception):
    """Raised when the journal refuses a write or fails verification."""


@dataclass(frozen=True)
class Event:
    seq: int
    at: str
    actor: str
    kind: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def event_hash(prev_hash: str, at: str, actor: str, kind: str, payload_json: str) -> str:
    material = "\x1f".join((prev_hash, at, actor, kind, payload_json)).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


class Journal:
    """A connection to one journal file. Not shared between threads."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._db = sqlite3.connect(self.path, isolation_level=None)
        self._db.execute("PRAGMA busy_timeout = 5000")  # wait for another writer, then fail
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute("PRAGMA foreign_keys = ON")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise JournalError(f"unknown journal schema version {version}")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Journal:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def append(self, actor: str, kind: str, payload: dict[str, Any], *, at: str | None = None) -> Event:
        """Append one event. Fails closed on anything it cannot attribute or serialise."""
        if not ACTOR.match(actor):
            raise JournalError(f"actor must be a platform identity, got {actor!r}")
        if not KIND.match(kind):
            raise JournalError(f"kind must be dotted lower_snake_case, got {kind!r}")
        if not isinstance(payload, dict):
            raise JournalError("payload must be a JSON object")
        try:
            payload_json = _canonical(payload)
        except (TypeError, ValueError) as exc:
            raise JournalError(f"payload is not JSON-serialisable: {exc}") from exc
        at = at or datetime.now(UTC).isoformat(timespec="microseconds")

        # BEGIN IMMEDIATE takes the write lock first, so two writers cannot fork the chain.
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            prev = row[0] if row else GENESIS
            digest = event_hash(prev, at, actor, kind, payload_json)
            cur = self._db.execute(
                "INSERT INTO events (at, actor, kind, payload, prev_hash, hash) VALUES (?, ?, ?, ?, ?, ?)",
                (at, actor, kind, payload_json, prev, digest),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        return Event(cur.lastrowid, at, actor, kind, json.loads(payload_json), prev, digest)

    def events(self, *, since: int = 0, kind: str | None = None) -> Iterator[Event]:
        # Two fixed statements rather than building SQL: every value is a bound parameter.
        if kind is None:
            rows = self._db.execute(
                "SELECT seq, at, actor, kind, payload, prev_hash, hash FROM events"
                " WHERE seq > ? ORDER BY seq",
                (since,),
            )
        else:
            rows = self._db.execute(
                "SELECT seq, at, actor, kind, payload, prev_hash, hash FROM events"
                " WHERE seq > ? AND kind = ? ORDER BY seq",
                (since, kind),
            )
        for seq, at, actor, k, payload, prev, digest in rows:
            yield Event(seq, at, actor, k, json.loads(payload), prev, digest)

    def head(self) -> tuple[int, str]:
        row = self._db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return (row[0], row[1]) if row else (0, GENESIS)

    def verify(self) -> int:
        """Recompute the whole hash chain. Returns the number of events, or raises JournalError."""
        prev, count, last_seq = GENESIS, 0, 0
        rows = self._db.execute(
            "SELECT seq, at, actor, kind, payload, prev_hash, hash FROM events ORDER BY seq"
        )
        for seq, at, actor, kind, payload, stored_prev, stored_hash in rows:
            if seq <= last_seq:
                raise JournalError(f"event {seq}: sequence out of order")
            if stored_prev != prev:
                raise JournalError(f"event {seq}: chain broken (an earlier event was removed or changed)")
            if event_hash(prev, at, actor, kind, payload) != stored_hash:
                raise JournalError(f"event {seq}: content does not match its hash")
            prev, last_seq, count = stored_hash, seq, count + 1
        return count

    def export_since(self, seq: int) -> list[dict[str, Any]]:
        """Rows after `seq`, as plain dicts, for the one-way push to OCI and backups."""
        return [
            {"seq": e.seq, "at": e.at, "actor": e.actor, "kind": e.kind,
             "payload": e.payload, "prev_hash": e.prev_hash, "hash": e.hash}
            for e in self.events(since=seq)
        ]


def main(argv: list[str] | None = None) -> int:
    """`python -m agent_platform.journal verify PATH`: check the hash chain (nightly and on demand)."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="agent_platform.journal")
    parser.add_argument("command", choices=["verify"])
    parser.add_argument("path")
    args = parser.parse_args(argv)
    if not Path(args.path).is_file():
        print(f"FAIL  no journal at {args.path}", file=sys.stderr)
        return 1
    try:
        with Journal(args.path) as journal:
            count = journal.verify()
    except (JournalError, sqlite3.DatabaseError) as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    print(f"PASS  journal intact: {count} events")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def snapshot(journal: Path, out: Path) -> int:
    """Write a consistent copy of the live journal to `out` and return its last sequence number.

    `VACUUM INTO` copies the file while others write to it. The copy is switched to an ordinary
    rollback journal, so it is one file, and moved into place in one step.
    """
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, prefix=".tmp-", suffix=".db")
    os.close(fd)
    tmp = Path(tmp_name)
    tmp.unlink()  # VACUUM INTO refuses to overwrite an existing file
    try:
        src = sqlite3.connect(f"{journal.resolve().as_uri()}?mode=ro", uri=True)
        try:
            src.execute("VACUUM INTO ?", (str(tmp),))
        finally:
            src.close()
        copy = sqlite3.connect(tmp)
        try:
            copy.execute("PRAGMA journal_mode = DELETE")  # no WAL or -shm next to the copy
            seq = copy.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
        finally:
            copy.close()
        os.chmod(tmp, 0o600)
        os.replace(tmp, out)
        return seq
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
