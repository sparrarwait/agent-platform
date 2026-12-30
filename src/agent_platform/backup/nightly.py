"""Nightly copy of the journal to Object Storage, and a restore that proves it (decision B132).

`run` is the launch daemon's job, as the platform account with the Mac's own OCI identity:

1. Take a consistent copy of the live journal, compress it, restore that to a scratch
   directory and recompute the hash chain.
2. Fetch the newest copy already in the bucket, restore and verify it too, and check that
   the live journal still contains that copy's last event. The hash chain alone can't show
   that a journal was replaced or cut short, but the last copy, which nobody can alter for
   30 days (B37), can. If the check fails nothing is uploaded.
3. Upload under a new name, read it back and compare it byte for byte.
4. Upload the few files that exist only on the Mac: its settings, and the roadmap (B232).
5. Once a week, upload the price history as one archive, and read it back (B412).
6. Leave the time for Prometheus. Only a run that got this far counts as a backup.

`restore` fetches the newest copy, or a named one, to a directory and verifies it. It works
from any machine with an OCI sign-in, because the day it matters the Mac may be gone.

The bucket encrypts every object with the Vault's master key, and the Mac's identity can
add and read objects there but not overwrite or delete them (infra/oci/storage.tf).

Standard library only; Object Storage is reached with the OCI CLI from Homebrew.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_platform.host import runs, textfile
from agent_platform.journal import Journal, JournalError, snapshot

BUCKET = "platform-backups"
JOURNAL_PREFIX = "journal/"
SETTINGS_PREFIX = "settings/"
PRICES_PREFIX = "prices/"
# Where the price job keeps its histories. Fixed here, so that no argument can point the copy elsewhere.
PRICES = Path("/Users/platform/data/marketdata/tiingo")
# A day short of a week, so that a run a few minutes early still counts as the seventh night.
PRICES_EVERY = timedelta(days=6, hours=12)
# journal/2026/12/22/20261222T033000Z-seq42.db.gz: names sort by time.
JOURNAL_NAME = re.compile(r"^journal/\d{4}/\d{2}/\d{2}/\d{8}T\d{6}Z-seq\d+\.db\.gz$")


class BackupError(Exception):
    """The backup or restore could not be completed or proven."""


@dataclass(frozen=True)
class Proc:
    returncode: int
    stdout: bytes
    stderr: bytes


Runner = Callable[[Sequence[str]], Proc]


def run_command(cmd: Sequence[str]) -> Proc:
    try:
        done = subprocess.run(list(cmd), capture_output=True, timeout=900, check=False)  # noqa: S603 - fixed argv
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Proc(127, b"", type(exc).__name__.encode())
    return Proc(done.returncode, done.stdout, done.stderr)


@dataclass(frozen=True)
class Bucket:
    """One bucket, through the OCI CLI: the backups, or the reporting feed (B112)."""

    oci_bin: Path
    config: Path
    profile: str = "DEFAULT"
    auth: str = "api_key"
    runner: Runner = run_command
    bucket: str = BUCKET

    def _oci(self, *args: str) -> bytes:
        proc = self.runner([
            str(self.oci_bin), "os", "object", *args, "--bucket-name", self.bucket,
            "--config-file", str(self.config), "--profile", self.profile, "--auth", self.auth,
        ])
        if proc.returncode != 0:
            status = re.search(rb'"status":\s*(\d{3})', proc.stderr)
            raise BackupError(f"object {args[0]} failed (exit {proc.returncode}"
                              f"{', HTTP ' + status.group(1).decode() if status else ''})")
        return proc.stdout

    def journal_copies(self) -> list[str]:
        """Names of the journal copies, oldest first."""
        return [n for n in self.names(JOURNAL_PREFIX) if JOURNAL_NAME.match(n)]

    def names(self, prefix: str) -> list[str]:
        """Every object whose name starts with `prefix`, sorted, which is oldest first."""
        out = self._oci("list", "--prefix", prefix, "--all", "--output", "json")
        try:
            answer = json.loads(out)
            # With nothing to list the CLI leaves "data" out and prints only "prefixes". Any
            # other shape is an error: mistaking it for an empty bucket would skip the check
            # against the last copy.
            objects = [] if set(answer) == {"prefixes"} else answer["data"]
            names = [o["name"] for o in objects]
        except (ValueError, KeyError, TypeError):
            raise BackupError("unexpected answer when listing the bucket") from None
        return sorted(names)

    def put(self, name: str, file: Path) -> None:
        # One request, and refused if the name exists: overwriting is not permitted anyway.
        self._oci("put", "--name", name, "--file", str(file), "--no-multipart", "--no-overwrite")

    def get(self, name: str, file: Path) -> None:
        self._oci("get", "--name", name, "--file", str(file))


@dataclass(frozen=True)
class Restored:
    path: Path
    events: int
    seq: int
    hash: str


def sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def compress(src: Path, dest: Path) -> None:
    with src.open("rb") as fin, gzip.open(dest, "wb") as fout:
        shutil.copyfileobj(fin, fout)


def restore(archive: Path, dest: Path) -> Restored:
    """Unpack a copy to `dest` and recompute its whole hash chain."""
    if dest.exists():
        raise BackupError(f"{dest} already exists; restore somewhere new")
    try:
        with gzip.open(archive, "rb") as fin, dest.open("xb") as fout:
            shutil.copyfileobj(fin, fout)
        with Journal(dest) as journal:
            events = journal.verify()
            seq, digest = journal.head()
    except (OSError, EOFError, sqlite3.Error, JournalError) as exc:
        raise BackupError(f"{archive.name} does not restore: {exc}") from exc
    return Restored(dest, events, seq, digest)


def continues(current: Path, previous: Restored) -> bool:
    """Whether `current` still holds the previous copy's last event, unchanged."""
    if previous.seq == 0:
        return True
    db = sqlite3.connect(f"{current.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = db.execute("SELECT hash FROM events WHERE seq = ?", (previous.seq,)).fetchone()
    finally:
        db.close()
    return row is not None and row[0] == previous.hash


def backup_prices(folder: Path, bucket: Bucket, scratch: Path, now: datetime) -> str | None:
    """A weekly copy of the whole price folder, earlier versions of changed histories included.

    Returns the new copy's name, or None when there is nothing to copy or last week's still counts.
    """
    if not folder.is_dir():
        return None
    copies = bucket.names(PRICES_PREFIX)
    if copies:
        try:
            last = datetime.strptime(copies[-1].removeprefix(PRICES_PREFIX), "%Y%m%dT%H%M%SZ.tar").replace(tzinfo=UTC)
        except ValueError:
            raise BackupError(f"unexpected name among the price copies: {copies[-1]}") from None
        if now - last < PRICES_EVERY:
            return None
    archive, readback = scratch / "prices.tar", scratch / "prices-readback.tar"
    # The histories are already compressed. Half-written files are left out.
    with tarfile.open(archive, "x") as tar:
        tar.add(folder, arcname=folder.name, filter=lambda item: None if item.name.endswith(".tmp") else item)
    name = f"{PRICES_PREFIX}{now:%Y%m%dT%H%M%SZ}.tar"
    bucket.put(name, archive)
    bucket.get(name, readback)
    if sha256(readback) != sha256(archive):
        raise BackupError(f"{name} reads back differently from what was sent")
    return name


def run(journal: Path, settings: Sequence[Path], bucket: Bucket, scratch: Path, now: datetime) -> str:
    """One night's backup. Returns the new copy's name, or raises without claiming success."""
    if not journal.is_file():
        raise BackupError(f"no journal at {journal}")
    copy, archive = scratch / "journal.db", scratch / "journal.db.gz"
    snapshot(journal, copy)
    compress(copy, archive)
    current = restore(archive, scratch / "restored.db")

    copies = bucket.journal_copies()
    if copies:
        fetched = scratch / "previous.db.gz"
        bucket.get(copies[-1], fetched)
        previous = restore(fetched, scratch / "previous.db")
        if not continues(current.path, previous):
            raise BackupError(f"the journal no longer contains event {previous.seq} as copied in {copies[-1]}: "
                              "it was replaced, cut short or rewritten. Nothing was uploaded")

    stamp = now.strftime("%Y/%m/%d/%Y%m%dT%H%M%SZ")
    name = f"{JOURNAL_PREFIX}{stamp}-seq{current.seq}.db.gz"
    bucket.put(name, archive)
    readback = scratch / "readback.db.gz"
    bucket.get(name, readback)
    if sha256(readback) != sha256(archive):
        raise BackupError(f"{name} reads back differently from what was sent")
    for path in settings:
        if not path.is_file():
            raise BackupError(f"no settings file at {path}")
        bucket.put(f"{SETTINGS_PREFIX}{stamp}/{path.name}", path)
    return name


def record(directory: Path, outcome: str, now: datetime) -> None:
    """`outcome` is attempt or success. Separate files, so a failure leaves the last success."""
    textfile.write(directory, f"backup_{outcome}.prom", [textfile.Gauge(
        f"platform_backup_last_{outcome}_timestamp_seconds", f"Last backup {outcome}.", now.timestamp())])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.backup.nightly", description=__doc__.splitlines()[0])
    parser.add_argument("--oci-bin", type=Path, default=Path("/opt/homebrew/bin/oci"))
    parser.add_argument("--oci-config", type=Path, default=Path.home() / ".oci" / "config")
    parser.add_argument("--profile", default="DEFAULT")
    parser.add_argument("--auth", choices=["api_key", "security_token"], default="api_key")
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="copy the journal to the bucket and prove the copy")
    p_run.add_argument("--journal", type=Path, required=True)
    p_run.add_argument("--settings", type=Path, action="append", default=[], help="a small file to copy too")
    p_run.add_argument("--if-there", type=Path, action="append", default=[],
                       help="the same, for a file that something else makes later")
    p_run.add_argument("--textfile-dir", type=Path, required=True)
    p_run.add_argument("--prices", action="store_true", help="copy the price histories weekly, once there are any")
    p_restore = sub.add_parser("restore", help="fetch a copy and verify it")
    p_restore.add_argument("--out", type=Path, required=True, help="the file to restore to; must not exist")
    p_restore.add_argument("--name", help="a copy's full name (default: the newest)")
    args = parser.parse_args(argv)

    os.umask(0o077)
    now = datetime.now(UTC)
    at = now.isoformat(timespec="seconds")
    bucket = Bucket(args.oci_bin, args.oci_config, args.profile, args.auth)
    try:
        with tempfile.TemporaryDirectory(prefix="backup-") as tmp:
            if args.command == "run":
                record(args.textfile_dir, "attempt", now)
                settings = [*args.settings, *(path for path in args.if_there if path.is_file())]
                name = run(args.journal, settings, bucket, Path(tmp), now)
                prices = backup_prices(PRICES, bucket, Path(tmp), now) if args.prices else None
                record(args.textfile_dir, "success", now)
                print(f"{at} PASS  backed up and read back {name}, and {len(settings)} settings file(s)"
                      + "".join(f"; {path.name} isn't there yet" for path in args.if_there if path not in settings)
                      + (f"; the week's price history as {prices}" if prices else ""))
            else:
                name = args.name or next(reversed(bucket.journal_copies()), None)
                if name is None:
                    raise BackupError("the bucket holds no journal copies")
                archive = Path(tmp) / "journal.db.gz"
                bucket.get(name, archive)
                got = restore(archive, args.out)
                print(f"{at} PASS  restored {name} to {got.path}: {got.events} events, last {got.seq}, hash {got.hash}")
    except (BackupError, OSError, sqlite3.Error) as exc:
        print(f"{at} FAIL  {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("backup", main))
