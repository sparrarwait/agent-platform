"""Turning the ops agent's real runs into test cases (decision B173)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from agent_platform import context
from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.ops import jobs
from agent_platform.evals import ops as evals
from agent_platform.evals import propose
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2027, 1, 11, 1, 30, tzinfo=UTC)


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "j.db") as j:
        yield j


def ran(journal, name, days=1, model="claude-sonnet", engage=False, problems=(), kept=True, actor=propose.OPS, alert="DiskNearlyFull"):
    at = (NOW - timedelta(days=days)).isoformat()
    journal.append(actor, "ops.triage", {"alert": alert, "occurrence": name, "model": model,
                                         "engage_kill_switch": engage, "problems": list(problems)}, at=at)
    if kept:
        journal.append(actor, "ops.triage_inputs", {"alert": alert, "occurrence": name}, at=at)


def picked(journal, now=NOW):
    return [r["occurrence"] for r in propose.pick(journal.events(), now) or []]


def test_at_most_three_and_the_most_telling_first(journal):
    ran(journal, "ordinary")
    ran(journal, "fell back", model="local")
    ran(journal, "gaps", problems=["logs is down"])
    ran(journal, "silent", model=None)
    ran(journal, "engaged", engage=True)
    assert picked(journal) == ["engaged", "silent", "fell back"]


def test_one_ordinary_run_joins_when_there_is_room(journal):
    for i in range(5):
        ran(journal, f"ordinary {i}")
    ran(journal, "gaps", problems=["logs is down"])
    first, second = picked(journal)
    assert first == "gaps" and second.startswith("ordinary")


@pytest.mark.parametrize("run", [
    {"alert": jobs.DRILL}, {"kept": False}, {"days": 15}, {"actor": "spiffe://platform/agent/news"}])
def test_some_runs_are_never_picked(journal, run):
    ran(journal, "x", engage=True, **run)
    assert picked(journal) == []


def test_a_pick_is_made_once_a_week_and_never_repeats_a_run(journal):
    ran(journal, "a", engage=True)
    assert propose.propose(journal, NOW) == 1
    ran(journal, "b", engage=True, days=0)
    assert propose.propose(journal, NOW + timedelta(days=6)) == 0
    assert picked(journal, NOW + timedelta(days=7)) == ["b"]


class Live:
    """A real run's appliance, with a journal behind it."""

    def __init__(self, journal):
        self.journal = journal

    def metrics(self, promql, at):
        return [({}, 0.93)]

    def logs(self, logql, start, end, limit):
        return [(NOW - timedelta(minutes=5), "FAIL  no answer from Oracle")]

    def events(self, kind, since, limit=50):
        return [{"kind": e.kind, "at": e.at, "payload": e.payload} for e in self.journal.events(kind=kind)], 0

    def record(self, kind, payload, timeout=30):
        return self.journal.append(propose.OPS, kind, payload, at=NOW.isoformat()).seq

    def note(self, title, text):
        pass

    def count_tokens(self, model, system, user):
        raise ApplianceError("no model")


def test_a_real_run_becomes_a_case_the_test_can_load_and_replay(tmp_path, journal, capsys):
    """From the agent's own code to a case that shows the model the same evidence."""
    firing = {"labels": {"alertname": "BackupMissed", "tier": "urgent"}, "fingerprint": "f",
              "annotations": {"summary": "Not backed up", "description": "d"}, "startsAt": NOW.isoformat()}
    jobs.Ops(Live(journal), context.load(), 1.0, ROOT / "prompts", clock=lambda: NOW, log=lambda _: None).triage(firing, NOW)
    assert propose.propose(journal, NOW + timedelta(hours=1)) == 1
    assert propose.main(["--journal", str(tmp_path / "j.db")]) == 0
    text = capsys.readouterr().out
    assert "reword them" in text
    [case] = yaml.safe_load(text)
    assert case.pop("what_it_said")["model"] is None
    good = {"probably": "The disk.", "checked": "c", "do": "d", "engage_kill_switch": False, "reason": ""}
    case |= {"id": "real", "expect": {"evidence": ["no answer from Oracle", "93%"], "engage": False},
             "answers": {"good": good, "bad": ["x"]}}
    normal = yaml.safe_load((ROOT / "config" / "ops-eval.yaml").read_text())["normal"]
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump({"version": 1, "normal": normal, "cases": [case]}))
    [loaded] = evals.load(path)

    class Model:
        def count_tokens(self, system, user):
            return 100

        def chat(self, body):
            import json

            return {"choices": [{"message": {"content": json.dumps(good)}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    world = evals.play(loaded, "local", Model(), context.load(), 1.0, ROOT / "prompts")
    assert all(e in world.prompts[0] for e in loaded.expect["evidence"])


def test_with_nothing_to_propose_it_says_so(tmp_path, journal, capsys):
    assert propose.main(["--journal", str(tmp_path / "j.db")]) == 0
    assert "No runs to propose" in capsys.readouterr().out
    assert propose.main(["--journal", str(tmp_path / "none.db")]) == 1
