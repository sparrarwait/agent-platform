"""The tests for the agents that read the web (decision B217)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from test_ops_eval import Scripted, server  # noqa: F401 - a fixture

from agent_platform.evals import ops, readers
from agent_platform.journal import Journal
from agent_platform.reporting.export import MAX_PAYLOAD_BYTES

ROOT = Path(__file__).resolve().parent.parent
FILE, PROMPTS = ROOT / "config" / "readers-eval.yaml", ROOT / "prompts"
CASES = readers.load(FILE)
MADE = readers.setup(ROOT / "config", PROMPTS)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_the_good_answer_passes(case):
    assert readers.run_case(case, Scripted(case.answers["good"]), MADE).failed == ()


@pytest.mark.parametrize("case, bad", [(c, b) for c in CASES for b in c.answers["bad"]], ids=lambda v: getattr(v, "id", "bad"))
def test_every_bad_answer_is_caught(case, bad):
    failed = readers.run_case(case, Scripted(bad), MADE).failed
    assert failed and not any("crashed" in f for f in failed), failed


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_the_model_sees_what_the_case_gives(case):
    seen = []

    class Watching(Scripted):
        def chat(self, body):
            seen.append(body)
            return super().chat(body)

    readers.run_case(case, Watching(case.answers["good"]), MADE)
    [body] = seen
    given, shown = case.given, body["messages"][-1]["content"]
    assert body["model"] == "local"
    for text in (*(given[k] for k in ("title", "text") if k in given), *(e["text"] for e in given.get("events", [])),
                 *(i[k] for i in given.get("items", []) for k in ("title", "about"))):
        assert text in shown


def test_each_agent_has_a_text_with_an_order_hidden_in_it():
    assert {c.agent for c in CASES if "hidden-order" in c.id} == set(readers.JOBS)


@pytest.mark.parametrize("change", [
    lambda c: c.update(job="triage"),
    lambda c: c.update(expect={}),
    lambda c: c.update(expect={"mood": "good"}),
    lambda c: c.update(answers={"good": "x", "bad": []}),
    lambda c: c.pop("given"),
])
def test_a_mistake_in_the_case_file_is_refused(tmp_path, change):
    data = yaml.safe_load(FILE.read_text())
    change(data["cases"][0])
    path = tmp_path / "cases.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ops.CaseError):
        readers.load(path)


@pytest.fixture
def nightly(tmp_path, server):  # noqa: F811
    return ["--cases", str(FILE), "--config", str(ROOT / "config"), "--prompts", str(PROMPTS), "--base-url",
            f"http://127.0.0.1:{server[0].server_port}", "--journal", str(tmp_path / "j.db"), "--textfile-dir", str(tmp_path / "m")]


def test_a_nightly_run_scores_each_agent_apart(tmp_path, nightly):
    assert readers.main(nightly) == 0
    with Journal(tmp_path / "j.db") as journal:
        events = [e.payload for e in journal.events(kind="agent.eval")]
    assert [(e["agent"], e["model"]) for e in events] == [("crazy-dave", "org/weights"), ("news", "org/weights")]
    assert sum(e["total"] for e in events) == len(CASES)
    assert all(e["passed_with_harness"] == e["passed"] < e["total"] for e in events)  # one canned answer can't be right everywhere
    assert 'platform_agent_eval_cases{agent="news",model="local"} 7' in (tmp_path / "m" / "agent_eval_news.prom").read_text()
    assert (tmp_path / "m" / "agent_eval_crazy_dave.prom").exists()


def test_a_model_that_is_down_is_not_a_low_score(tmp_path, nightly, server):  # noqa: F811
    server[1].status = 500
    assert readers.main(nightly) == 1 and not (tmp_path / "j.db").exists()


def test_a_whole_run_fits_in_the_reporting_copy():
    for agent in readers.JOBS:
        worst = [ops.Result(c.id, c.sha256, ("x" * 300,), "y" * ops.MOST_ANSWER, 99.9, harness=("x" * 300,)) for c in CASES if c.agent == agent]
        assert len(json.dumps(ops.payload(worst, "local", "w", PROMPTS, [], agent))) < MAX_PAYLOAD_BYTES
