"""Turn config/analytics.yaml into the SET statements every DuckDB connection runs first.

Decision B85: DuckDB loads only extensions shipped in the image and locks its settings,
and it is capped so analytics stays inside Colima's share of the Mac (B31)
and the utilisation target (B108). Callers do:

    limits = duckdb_config.load()
    with duckdb_config.one_at_a_time(limits):
        con = duckdb.connect()
        for statement in duckdb_config.settings_sql(limits):
            con.execute(statement)
        con.execute(duckdb_config.attach_journal_sql(limits.journal_snapshot))
        ...

This module does not import DuckDB, so the limits are tested without it.
"""

from __future__ import annotations

import fcntl
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "analytics.yaml"
SAFE_PATH = re.compile(r"^/[A-Za-z0-9/_.-]+$")
# Extensions an agent may load, all core DuckDB extensions shipped in the image.
KNOWN_EXTENSIONS = frozenset({"sqlite", "httpfs"})


@dataclass(frozen=True)
class DuckDBLimits:
    memory_limit_gb: float
    threads: int
    temp_directory: str
    max_temp_directory_size_gb: float
    journal_attach_read_only: bool
    extension_directory: str
    extensions: tuple[str, ...]
    journal_snapshot: str
    lock_file: str


def parse(data: object) -> DuckDBLimits:
    if not isinstance(data, dict) or data.get("version") != 1 or set(data) != {"version", "duckdb"}:
        raise ValueError("analytics config needs version: 1 and a duckdb section")
    d = data["duckdb"]
    keys = {"memory_limit_gb", "threads", "temp_directory", "max_temp_directory_size_gb", "journal_attach_read_only",
            "extension_directory", "extensions", "journal_snapshot", "lock_file"}
    if not isinstance(d, dict) or set(d) != keys:
        raise ValueError(f"duckdb section needs exactly: {sorted(keys)}")
    exts = d["extensions"]
    if not isinstance(exts, list) or not set(exts) <= KNOWN_EXTENSIONS or len(set(exts)) != len(exts):
        raise ValueError(f"extensions must be a list drawn from {sorted(KNOWN_EXTENSIONS)}")
    limits = DuckDBLimits(**{**d, "extensions": tuple(exts)})
    if not (0 < limits.memory_limit_gb <= 8 and isinstance(limits.threads, int) and 1 <= limits.threads <= 8):
        raise ValueError("memory_limit_gb must be in (0, 8] and threads in 1..8")
    if not SAFE_PATH.match(limits.temp_directory) or ".." in limits.temp_directory:
        raise ValueError("temp_directory must be a plain absolute path")
    if not 0 < limits.max_temp_directory_size_gb <= 50:
        raise ValueError("max_temp_directory_size_gb must be in (0, 50]")
    for name in ("extension_directory", "journal_snapshot", "lock_file"):
        value = getattr(limits, name)
        if not isinstance(value, str) or not SAFE_PATH.match(value) or ".." in value:
            raise ValueError(f"{name} must be a plain absolute path")
    if limits.journal_snapshot.startswith(("/data/journal/", "/data/journal.")):
        raise ValueError("journal_snapshot must be the hourly copy, never the live journal")
    if limits.journal_attach_read_only is not True:
        raise ValueError("the journal is only ever attached read-only")
    return limits


def load(path: Path = DEFAULT_PATH) -> DuckDBLimits:
    if path.suffix == ".json":
        return parse(json.loads(path.read_text()))
    import yaml  # noqa: PLC0415

    return parse(yaml.safe_load(path.read_text()))


def settings_sql(limits: DuckDBLimits) -> list[str]:
    """Every statement a new connection runs, in order. The lock comes after the last SET."""
    return [
        f"SET memory_limit = '{limits.memory_limit_gb:g}GB'",
        f"SET threads = {limits.threads}",
        f"SET temp_directory = '{limits.temp_directory}'",
        f"SET max_temp_directory_size = '{limits.max_temp_directory_size_gb:g}GB'",
        # No code from the internet: only extensions already in the image, loaded by name.
        f"SET extension_directory = '{limits.extension_directory}'",
        "SET autoinstall_known_extensions = false",
        "SET autoload_known_extensions = false",
        "SET allow_community_extensions = false",
        "SET allow_unsigned_extensions = false",
        *(f"LOAD {name}" for name in limits.extensions),
        # Last: agent code can't change any setting above on this connection.
        "SET lock_configuration = true",
    ]


@contextmanager
def one_at_a_time(limits: DuckDBLimits) -> Iterator[None]:
    """Hold the DuckDB lock for the life of a connection; blocks while another job has it."""
    with open(limits.lock_file, "a") as fh:  # noqa: PTH123
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def attach_journal_sql(journal_path: str) -> str:
    """Read the journal's hourly copy (never the live file) without any chance of writing to it."""
    if not SAFE_PATH.match(journal_path) or ".." in journal_path:
        raise ValueError("journal path must be a plain absolute path")
    return f"ATTACH '{journal_path}' AS journal (TYPE sqlite, READ_ONLY)"
