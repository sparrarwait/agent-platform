"""Every measure has a loop, or says what will close it, and the Mac checks each day (decision B422)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import yaml

from agent_platform.host import loops
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
DOMAINS = [yaml.safe_load(f.read_text()) for f in sorted((ROOT / "config/domains").glob("*.yaml"))]
MEASURES = loops.register(ROOT)
ITEMS = {i["id"]: i for i in yaml.safe_load((ROOT / "roadmap/items.yaml").read_text())["items"]}
RULES = yaml.safe_load((ROOT / "mac/monitoring/rules/platform.yml").read_text())
ALERTS = {r["alert"] for g in RULES["groups"] for r in g["rules"] if "alert" in r}
KEYS = {"id", "what", "of", "loop", "bar", "alerts", "gate", "next", "arrives", "protects", "runs", "acts", "jobs", "waits"}
PROTECTS = {"Correctness", "Cost", "Recovery", "Room", "Security", "Usefulness", "Visibility"}
RUNS = {"every change", "all the time", "several times a day", "daily", "nightly", "weekly", "monthly", "on request",
        "not yet"}


def test_every_measure_is_written_the_same_way():
    ids = [m["id"] for m in MEASURES]
    assert len(ids) == len(set(ids))
    for m in MEASURES:
        assert {"id", "what", "of", "loop", "bar", "protects", "runs"} <= set(m) <= KEYS, m["id"]
        assert m["protects"] in PROTECTS and m["runs"] in RUNS, m["id"]
        assert m["loop"] in ("closed", "half", "open"), m["id"]
        assert set(m.get("alerts", [])) <= ALERTS, m["id"]


def test_every_merge_check_is_a_check_of_its_own():
    """A new job that can stop a merge is a new fitness function, so it is listed."""
    for name in ("ci", "security", "codeql"):
        path = f".github/workflows/{name}.yml"
        listed = {j for m in MEASURES if m.get("gate") == path for j in m["jobs"]}
        assert listed == set(yaml.safe_load((ROOT / path).read_text())["jobs"]), path


def test_every_alert_belongs_to_a_measure():
    """A new check is a new measure, so its domain's file has to say so. The loop check's own alerts are
    left out, or it would count itself, and so is the one that is always ringing."""
    own = {"Watchdog", "LoopNotActioned", "LoopFigureMissing", "LoopStillOpen"}
    claimed = {a for m in MEASURES for a in m.get("alerts", [])}
    assert not ALERTS - claimed - own, "add each to a measure in its domain's file in config/domains/"


def test_every_part_has_a_measure_or_says_why_not():
    parts = {e["id"] for d in DOMAINS for e in d["explains"]}
    measured = {p for m in MEASURES for p in m["of"]}
    unmeasured = {p for d in DOMAINS for p in d.get("unmeasured", {})}
    assert not parts - measured - unmeasured, "say what each is measured by, or why it isn't, in its domain's file"
    assert not (measured | unmeasured) - parts, "no such part"
    assert not measured & unmeasured


def test_a_closed_loop_raises_an_alert_or_blocks_a_merge():
    for m in MEASURES:
        if m["loop"] == "closed":
            assert m.get("alerts") or (ROOT / m.get("gate", "nothing")).is_file(), m["id"]


def test_a_closed_measure_with_an_alert_says_which_figure_must_keep_arriving():
    """An alert on a figure that has stopped never fires, so silence would read as good news."""
    for m in MEASURES:
        if m["loop"] == "closed" and m.get("alerts"):
            assert m.get("arrives", "").startswith("present_over_time("), m["id"]


def test_only_a_half_loop_can_wait_for_the_owner_on_purpose():
    for m in MEASURES:
        if "waits" in m:
            assert m["waits"] == "you" and m["loop"] == "half", m["id"]


def test_a_loop_that_is_not_closed_names_work_still_to_do():
    for m in MEASURES:
        if m["loop"] != "closed":
            item = ITEMS[m["next"]]
            assert "done" not in item and (item.get("partly") or not item.get("built")), \
                f"{m['id']}: {m['next']} is finished, so close the loop or name what is left"


def test_a_job_with_no_test_is_not_called_closed():
    jobs = yaml.safe_load((ROOT / "config/models.yaml").read_text())["jobs"]
    for job in jobs:
        if job["test"] is None:
            found = [m for m in MEASURES if job["agent"] in m["of"]]
            assert any(m["loop"] != "closed" for m in found), job["agent"]


NOW = datetime(2027, 1, 10, 6, tzinfo=UTC)
SOME = [
    {"id": "a", "what": "A", "of": [], "loop": "closed", "bar": "b", "alerts": ["Low"], "arrives": "a_figure"},
    {"id": "b", "what": "B", "of": [], "loop": "open", "bar": "b"},
    {"id": "c", "what": "C", "of": [], "loop": "half", "bar": "b", "waits": "you"},
]


def prometheus(firing: list[str], arriving: bool):
    def ask(query: str, at: datetime) -> list:
        if query == loops.FIRED:
            return [({"alertname": name}, 1.0) for name in firing]
        return [({}, 1.0)] if arriving else []
    return ask


def test_it_finds_what_is_below_missing_and_open():
    assert loops.look(SOME, prometheus(["Low", "Other"], False), NOW) == {"below": ["a"], "missing": ["a"], "open": ["b"]}
    assert loops.look(SOME, prometheus([], True), NOW) == {"below": [], "missing": [], "open": ["b"]}


def test_the_days_count_runs_on_while_nothing_changes():
    found = {"below": ["a"], "missing": [], "open": ["b"]}
    first = loops.since(found, {}, date(2027, 1, 3))
    later = loops.since(found, first, date(2027, 1, 10))
    assert later["below"] == {"a": "2027-01-03"}
    cleared = loops.since({"below": [], "missing": [], "open": ["b"]}, later, date(2027, 1, 11))
    assert loops.since(found, cleared, date(2027, 1, 12))["below"] == {"a": "2027-01-12"}
    days = {(g.name, g.labels.get("measure")): g.value for g in loops.gauges(SOME, later, NOW)}
    assert days["platform_loop_days_below", "a"] == 7


def test_a_recovery_is_kept_with_the_days_it_took():
    below = loops.since({"below": ["a"], "missing": [], "open": []}, {}, date(2027, 1, 3))
    clear = {"below": [], "missing": [], "open": []}
    assert loops.recovered(clear, below, date(2027, 1, 8)) == {"a": 5}
    assert loops.recovered({**clear, "below": ["a"]}, below, date(2027, 1, 8)) == {}
    made = {(g.name, g.labels.get("measure")): g.value for g in loops.gauges(SOME, loops.since(clear, below, date(2027, 1, 8)), NOW, {"a": 5})}
    assert made["platform_loop_recovered_days", "a"] == 5


def test_a_check_is_kept_in_the_journal_and_left_for_grafana(tmp_path, capsys):
    args = ["--root", str(ROOT), "--journal", str(tmp_path / "journal.db"), "--textfile-dir", str(tmp_path),
            "--page", str(tmp_path / "loops.json")]
    assert loops.main(args, prometheus(["BackupMissed"], True)) == 0
    with Journal(tmp_path / "journal.db") as journal:
        [event] = journal.events(kind=loops.KIND)
    assert list(event.payload["below"]) == ["backups"] and event.payload["measures"] == len(MEASURES)
    assert event.payload["recovered"] == {}
    assert 'platform_loop_days_below{measure="backups"' in (tmp_path / "loops.prom").read_text()
    assert loops.main(args, prometheus([], True)) == 0
    with Journal(tmp_path / "journal.db") as journal:
        assert list(journal.events(kind=loops.KIND))[-1].payload["recovered"] == {"backups": 0}
    assert 'platform_loop_recovered_days{measure="backups"' in (tmp_path / "loops.prom").read_text()
    shown = json.loads((tmp_path / "loops.json").read_text())
    assert [f["id"] for f in shown["recovered"]] == ["backups"] and len(shown["measures"]) == len(MEASURES)
    assert not any("below" in m for m in shown["measures"])


def test_a_check_that_cannot_ask_records_nothing(tmp_path, capsys):
    def down(query: str, at: datetime) -> list:
        raise loops.DayError("port 9090 could not be asked")

    assert loops.main(["--root", str(ROOT), "--textfile-dir", str(tmp_path)], down) == 1
    assert not (tmp_path / "loops.prom").exists()


@pytest.mark.parametrize("measure", [m for m in MEASURES if "arrives" in m], ids=lambda m: m["id"])
def test_a_figure_it_looks_for_is_one_something_writes(measure):
    name = measure["arrives"].split("(")[1].split("[")[0].split("{")[0]
    written = [f for d in ("src", "mac") for kind in ("*.py", "*.yml", "*.alloy") for f in (ROOT / d).rglob(kind)
               if name in f.read_text()]
    assert written, f"nothing writes {name}"
