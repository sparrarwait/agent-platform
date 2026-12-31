"""The containers that are always on fit inside Colima's memory (decisions B31, B120)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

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
    for compose in ("monitoring", "appliance", "agents", "pages", "front-door"):
        services = yaml.safe_load((ROOT / "mac" / compose / "compose.yaml").read_text())["services"]
        total += sum(_gb(s["mem_limit"]) for s in services.values() if not s.get("profiles"))
    return total


def test_the_always_on_containers_leave_room_for_one_run_containers():
    left = VARS["colima_memory_gb"] - COLIMA_OVERHEAD_GB - resident_containers_gb()
    assert left >= 0.5, f"only {left:.2f} GB left in Colima; keep 0.5 GB for agents that run once"
