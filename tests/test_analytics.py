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
    total = 0.0
    for compose in ("monitoring", "appliance"):
        services = yaml.safe_load((ROOT / "mac" / compose / "compose.yaml").read_text())["services"]
        total += sum(_gb(s["mem_limit"]) for s in services.values())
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
        "SET memory_limit = '3GB'",
        "SET threads = 4",
        "SET temp_directory = '/data/duckdb-spill'",
        "SET max_temp_directory_size = '20GB'",
    ]


def test_the_journal_is_attached_read_only():
    sql = duckdb_config.attach_journal_sql("/data/journal/journal.db")
    assert sql.endswith("(TYPE sqlite, READ_ONLY)")
    with pytest.raises(ValueError):
        duckdb_config.attach_journal_sql("/data/journal/x.db' (TYPE sqlite); --")


@pytest.mark.parametrize(
    "change",
    [{"memory_limit_gb": 16}, {"threads": 0}, {"temp_directory": "relative"},
     {"temp_directory": "/data/../etc"}, {"journal_attach_read_only": False},
     {"max_temp_directory_size_gb": 500}, {"extra": 1}],
)
def test_bad_limits_are_refused(change):
    data = yaml.safe_load((ROOT / "config" / "analytics.yaml").read_text())
    data["duckdb"].update(change)
    with pytest.raises((ValueError, TypeError)):
        duckdb_config.parse(data)


def test_spill_directory_is_on_the_data_volume_and_not_backed_up():
    assert "duckdb-spill" in VARS["platform_data_dirs"]
    assert duckdb_config.load().temp_directory == "/data/duckdb-spill"
