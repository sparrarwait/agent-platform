"""DuckDB's limits fit the Mac's budget (decisions B31, B85, B108)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from agent_platform.analytics import duckdb_config

ROOT = Path(__file__).resolve().parent.parent
VARS = yaml.safe_load((ROOT / "mac" / "ansible" / "group_vars" / "all.yml").read_text())
COLIMA_OVERHEAD_GB = 0.75  # the VM's own kernel and Docker engine


def _gb(limit: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([mg])", limit)
    assert m, limit
    return float(m.group(1)) / (1024 if m.group(2) == "m" else 1)


def resident_containers_gb() -> float:
    """Everything that is always up. One-run containers (B160) use the 0.5 GB kept for agents."""
    total = 0.0
    for compose in ("monitoring", "appliance", "agents", "pages"):
        services = yaml.safe_load((ROOT / "mac" / compose / "compose.yaml").read_text())["services"]
        total += sum(_gb(s["mem_limit"]) for s in services.values() if not s.get("profiles"))
    return total


def test_duckdb_fits_beside_the_always_on_containers():
    limits = duckdb_config.load()
    left = VARS["colima_memory_gb"] - COLIMA_OVERHEAD_GB - resident_containers_gb()
    assert limits.memory_limit_gb <= left - 0.5, f"only {left:.2f} GB left in Colima; keep 0.5 GB for agents"


def test_duckdb_leaves_cpu_for_the_rest_of_the_mac():
    assert duckdb_config.load().threads <= VARS["colima_cpus"] // 2


def test_settings_sql_applies_every_limit():
    sql = duckdb_config.settings_sql(duckdb_config.load())
    assert sql == [
        "SET memory_limit = '1.5GB'",
        "SET threads = 4",
        "SET temp_directory = '/data/duckdb-spill'",
        "SET max_temp_directory_size = '20GB'",
        "SET extension_directory = '/opt/duckdb/extensions'",
        "SET autoinstall_known_extensions = false",
        "SET autoload_known_extensions = false",
        "SET allow_community_extensions = false",
        "SET allow_unsigned_extensions = false",
        "LOAD sqlite",
        "SET lock_configuration = true",
    ]


def test_no_extension_is_downloaded_and_settings_are_locked_last():
    # Extensions are code: only those shipped in the image load, and agent code can't
    # change a limit or switch downloads back on afterwards (review finding H4).
    sql = duckdb_config.settings_sql(duckdb_config.load())
    assert "SET autoinstall_known_extensions = false" in sql
    assert "SET autoload_known_extensions = false" in sql
    assert not any(s.upper().startswith(("INSTALL", "FORCE INSTALL")) for s in sql)
    assert sql[-1] == "SET lock_configuration = true"


def test_the_journal_is_attached_read_only():
    sql = duckdb_config.attach_journal_sql("/data/journal/journal.db")
    assert sql.endswith("(TYPE sqlite, READ_ONLY)")
    with pytest.raises(ValueError):
        duckdb_config.attach_journal_sql("/data/journal/x.db' (TYPE sqlite); --")


@pytest.mark.parametrize(
    "change",
    [{"memory_limit_gb": 16}, {"threads": 0}, {"temp_directory": "relative"},
     {"temp_directory": "/data/../etc"}, {"journal_attach_read_only": False},
     {"max_temp_directory_size_gb": 500}, {"extra": 1},
     {"extensions": ["spatial"]}, {"extensions": "sqlite"}, {"extensions": ["sqlite", "sqlite"]},
     {"extension_directory": "relative"}],
)
def test_bad_limits_are_refused(change):
    data = yaml.safe_load((ROOT / "config" / "analytics.yaml").read_text())
    data["duckdb"].update(change)
    with pytest.raises((ValueError, TypeError)):
        duckdb_config.parse(data)


def test_spill_directory_is_on_the_data_volume_and_not_backed_up():
    assert "duckdb-spill" in VARS["platform_data_dirs"]
    assert duckdb_config.load().temp_directory == "/data/duckdb-spill"


def test_duckdb_reads_the_hourly_copy_not_the_live_journal():
    limits = duckdb_config.load()
    assert limits.journal_snapshot == "/data/journal-snapshot/journal.db"
    assert "journal-snapshot" in VARS["platform_data_dirs"]
    data = yaml.safe_load((ROOT / "config" / "analytics.yaml").read_text())
    data["duckdb"]["journal_snapshot"] = "/data/journal/journal.db"
    with pytest.raises(ValueError):
        duckdb_config.parse(data)


def test_only_one_duckdb_job_holds_the_lock(tmp_path):
    import fcntl
    import os

    data = yaml.safe_load((ROOT / "config" / "analytics.yaml").read_text())
    data["duckdb"]["lock_file"] = str(tmp_path / ".lock")
    limits = duckdb_config.parse(data)
    with duckdb_config.one_at_a_time(limits):
        fd = os.open(limits.lock_file, os.O_RDONLY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
    fd = os.open(limits.lock_file, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free again once the job ends
    finally:
        os.close(fd)


def test_snapshot_is_a_consistent_rollback_journal_copy(tmp_path):
    import sqlite3

    from agent_platform.analytics import snapshot
    from agent_platform.journal import Journal

    live = tmp_path / "journal" / "journal.db"
    live.parent.mkdir()
    with Journal(live) as journal:
        journal.append("spiffe://platform/system/test", "test.one", {"n": 1})
        journal.append("spiffe://platform/system/test", "test.two", {"n": 2})
        out = tmp_path / "journal-snapshot" / "journal.db"
        assert snapshot.snapshot(live, out) == 2  # while the writer is still open
    copy = sqlite3.connect(out)
    assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert copy.execute("SELECT count(*) FROM events").fetchone()[0] == 2
    copy.close()
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert not any(p.name.startswith(".tmp-") for p in out.parent.iterdir())
