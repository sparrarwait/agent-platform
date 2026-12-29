"""The list of scripts and their risk (B262): complete, so that a new script can't go unsorted unnoticed."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROWS = yaml.safe_load((ROOT / "config/script-risk.yaml").read_text())["scripts"]


def scripts() -> set[str]:
    found = {p for pattern in ("scripts/*", "infra/**/*.sh", "mac/**/*.sh", "mac/**/*.swift", "mac/**/*.py")
             for p in ROOT.glob(pattern) if p.is_file() and p.suffix != ".pyc"}
    found |= {p for p in (ROOT / "src/agent_platform").rglob("*.py") if '__name__ == "__main__"' in p.read_text()}
    return {p.relative_to(ROOT).as_posix() for p in found}


def test_every_script_is_sorted_and_every_entry_exists():
    assert {row["file"] for row in ROWS} == scripts()


def test_each_entry_is_well_formed():
    assert len({row["id"] for row in ROWS}) == len(ROWS)
    for row in ROWS:
        assert row["risk"] in {"none", "low", "high"}, row["id"]
        assert row["command"] and row["does"] and row["undo"], row["id"]
        # Something a model is never offered can't also be free to run.
        assert not row.get("never_by_model") or row["risk"] == "high", row["id"]
