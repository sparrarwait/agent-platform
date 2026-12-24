"""Nightly copy of the journal, as Parquet, for the reporting database (decisions B111 and B112).

The launch daemon runs this as the platform account with the Mac's own OCI identity:

1. Take a consistent copy of the live journal and recompute its hash chain.
2. Write every event to one Parquet file and count the rows back.
3. Upload it under a new name that carries the row count and last event, so the database can
   tell a complete load from a partial one.
4. Leave the time for Prometheus. Only a run that got this far counts.

Each file is the whole journal, so any one of them can rebuild the database's copy. The
bucket deletes files after 7 days. The Mac can add files there, but not read, replace or
delete them (infra/oci/feed.tf), and nothing comes back from the database.

The live journal is never opened by DuckDB: rows go through a scratch file.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from agent_platform.analytics.snapshot import snapshot
from agent_platform.backup.nightly import BackupError, Bucket
from agent_platform.host import runs, textfile
from agent_platform.journal import Journal, JournalError

BUCKET = "platform-reporting-feed"
PREFIX = "journal/"
# The longest text column the database can hold. An event can't be edited, so one that is too
# long is sent as a marker instead of stopping the copy every night.
MAX_PAYLOAD_BYTES = 32767
COLUMNS = {
    "seq": "BIGINT", "event_at": "VARCHAR", "actor": "VARCHAR", "kind": "VARCHAR",
    "payload": "VARCHAR", "prev_hash": "VARCHAR", "hash": "VARCHAR",
}


class ExportError(Exception):
    """The copy could not be made or sent."""


def payload_text(payload: dict) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    size = len(text.encode())
    return text if size <= MAX_PAYLOAD_BYTES else json.dumps({"_too_long_for_reporting_bytes": size})


def write_rows(journal: Journal, dest: Path) -> int:
    """One JSON object per line, in journal order."""
    count = 0
    with dest.open("x", encoding="utf-8") as out:
        for e in journal.events():
            row = {"seq": e.seq, "event_at": e.at, "actor": e.actor, "kind": e.kind,
                   "payload": payload_text(e.payload), "prev_hash": e.prev_hash, "hash": e.hash}
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            count += 1
    return count


def to_parquet(rows: Path, dest: Path, scratch: Path) -> int:
    """Convert to Parquet and return the number of rows the file really holds."""
    db = duckdb.connect(config={
        "memory_limit": "1GB", "threads": 2, "temp_directory": str(scratch),
        "autoinstall_known_extensions": False, "autoload_known_extensions": False,
    })
    try:
        db.read_json(str(rows), format="newline_delimited", columns=COLUMNS).write_parquet(
            str(dest), compression="snappy")
        return db.read_parquet(str(dest)).count("*").fetchall()[0][0]
    finally:
        db.close()


def run(journal: Path, bucket: Bucket, scratch: Path, now: datetime) -> str:
    """Send one copy. Returns its name, or raises without claiming success."""
    if not journal.is_file():
        raise ExportError(f"no journal at {journal}")
    copy, rows, parquet = scratch / "journal.db", scratch / "rows.ndjson", scratch / "journal.parquet"
    snapshot(journal, copy)
    with Journal(copy) as j:
        events = j.verify()
        seq, _ = j.head()
        written = write_rows(j, rows)
    held = to_parquet(rows, parquet, scratch)
    if not events == written == held:
        raise ExportError(f"the journal has {events} events but the copy holds {held}. Nothing was uploaded")
    name = f"{PREFIX}{now:%Y%m%dT%H%M%SZ}-rows{held}-seq{seq}.parquet"
    bucket.put(name, parquet)
    return name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.reporting.export", description=__doc__.splitlines()[0])
    parser.add_argument("--oci-bin", type=Path, default=Path("/opt/homebrew/bin/oci"))
    parser.add_argument("--oci-config", type=Path, default=Path.home() / ".oci" / "config")
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    os.umask(0o077)
    now = datetime.now(UTC)
    at = now.isoformat(timespec="seconds")
    try:
        with tempfile.TemporaryDirectory(prefix="reporting-") as tmp:
            name = run(args.journal, Bucket(args.oci_bin, args.oci_config, bucket=BUCKET), Path(tmp), now)
        textfile.write(args.textfile_dir, "reporting_push.prom", [textfile.Gauge(
            "platform_reporting_push_last_success_timestamp_seconds",
            "Last copy sent to the reporting bucket.", now.timestamp())])
    except (ExportError, BackupError, JournalError, OSError, sqlite3.Error, duckdb.Error) as exc:
        print(f"{at} FAIL  {exc}", file=sys.stderr)
        return 1
    print(f"{at} PASS  sent {name}")
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("reporting-export", main))
