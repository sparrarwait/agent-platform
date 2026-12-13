"""Turn config/analytics.yaml into the SET statements every DuckDB connection runs first.

Decision B85: DuckDB is capped so analytics stays inside Colima's share of the Mac (B31)
and the utilisation target (B108). Callers do:

    con = duckdb.connect()
    for statement in duckdb_config.settings_sql(duckdb_config.load()):
        con.execute(statement)

This module does not import DuckDB, so the limits are tested without it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "analytics.yaml"
SAFE_PATH = re.compile(r"^/[A-Za-z0-9/_.-]+$")


@dataclass(frozen=True)
class DuckDBLimits:
    memory_limit_gb: float
    threads: int
    temp_directory: str
    max_temp_directory_size_gb: float
    journal_attach_read_only: bool


def parse(data: object) -> DuckDBLimits:
    if not isinstance(data, dict) or data.get("version") != 1 or set(data) != {"version", "duckdb"}:
        raise ValueError("analytics config needs version: 1 and a duckdb section")
    d = data["duckdb"]
    keys = {"memory_limit_gb", "threads", "temp_directory", "max_temp_directory_size_gb", "journal_attach_read_only"}
    if not isinstance(d, dict) or set(d) != keys:
        raise ValueError(f"duckdb section needs exactly: {sorted(keys)}")
    limits = DuckDBLimits(**d)
    if not (0 < limits.memory_limit_gb <= 8 and isinstance(limits.threads, int) and 1 <= limits.threads <= 8):
        raise ValueError("memory_limit_gb must be in (0, 8] and threads in 1..8")
    if not SAFE_PATH.match(limits.temp_directory) or ".." in limits.temp_directory:
        raise ValueError("temp_directory must be a plain absolute path")
    if not 0 < limits.max_temp_directory_size_gb <= 50:
        raise ValueError("max_temp_directory_size_gb must be in (0, 50]")
    if limits.journal_attach_read_only is not True:
        raise ValueError("the journal is only ever attached read-only")
    return limits


def load(path: Path = DEFAULT_PATH) -> DuckDBLimits:
    if path.suffix == ".json":
        return parse(json.loads(path.read_text()))
    import yaml  # noqa: PLC0415

    return parse(yaml.safe_load(path.read_text()))


def settings_sql(limits: DuckDBLimits) -> list[str]:
    return [
        f"SET memory_limit = '{limits.memory_limit_gb:g}GB'",
        f"SET threads = {limits.threads}",
        f"SET temp_directory = '{limits.temp_directory}'",
        f"SET max_temp_directory_size = '{limits.max_temp_directory_size_gb:g}GB'",
    ]


def attach_journal_sql(journal_path: str) -> str:
    """Read the SQLite journal without any chance of writing to it."""
    if not SAFE_PATH.match(journal_path) or ".." in journal_path:
        raise ValueError("journal path must be a plain absolute path")
    return f"ATTACH '{journal_path}' AS journal (TYPE sqlite, READ_ONLY)"
