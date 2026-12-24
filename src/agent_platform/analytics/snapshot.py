"""Hourly read-only copy of the journal for analytics (decision B85, review finding H5).

The journal is SQLite in WAL mode, written on the Mac itself. WAL needs every process
that opens the file to share memory on one machine, so containers in Colima must never
open the live file through the VM's file share. Instead this job, run hourly on the Mac
as the platform account, writes a consistent copy with `VACUUM INTO`, switches the copy
to an ordinary rollback journal, and moves it into place atomically. DuckDB attaches
the copy read-only; it is at most an hour old.

Standard library only. Usage:

    python -m agent_platform.analytics.snapshot --journal JOURNAL --out SNAPSHOT
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from agent_platform.host import runs

JOURNAL = Path("/Users/platform/data/journal/journal.db")
SNAPSHOT = Path("/Users/platform/data/journal-snapshot/journal.db")


def snapshot(journal: Path, out: Path) -> int:
    """Copy the journal to `out` and return the copy's last sequence number."""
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.analytics.snapshot", description=__doc__.splitlines()[0])
    parser.add_argument("--journal", type=Path, default=JOURNAL)
    parser.add_argument("--out", type=Path, default=SNAPSHOT)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        seq = snapshot(args.journal, args.out)
    except (OSError, sqlite3.Error) as exc:
        print(f"FAIL  journal snapshot: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"Journal snapshot at seq {seq}.")
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("journal-snapshot", main))
