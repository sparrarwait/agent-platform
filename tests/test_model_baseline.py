"""The baseline of local models: the same tests for each, then the harness on the best (decision B426)."""

from __future__ import annotations

import itertools
import re
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_platform.evals import harness
from agent_platform.host import model_baseline as mb
from agent_platform.host import model_trial as mt
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
MODELS = [SimpleNamespace(label=n, weights=f"x/{n}") for n in ("usual", "slow", "quick", "poor")]


def lines(right, seconds=2.0):
    return [f"m (x/m): 9/10 passed, p50 {seconds}s, 20 tokens/s", f"m (x/m): 28/30 passed, p50 {seconds}s, 20 tokens/s",
            f"m (x/m): 12/14 passed, p50 {seconds}s, 20 tokens/s", f"2026 PASS  scored {right} of 16, p50 3s", "2026 PASS  scored crazy-dave 8 of 11, news 5 of 7"]


REPORT = ["PASS  ops: 15, 15, 14 of 16 (needs 14 every round; model alone 8, 8, 8)",
          "not yet  news: 5, 4, 4 of 7 (needs 7 every round; model alone 5, 4, 4)"]
SAID = {"usual": lines(8), "slow": lines(12, 9.0), "quick": lines(12, 3.0), "poor": lines(2)}
PLAIN = {"usual": 6, "slow": 12, "quick": 13, "poor": 2}  # the ops days with no reasoning first


@pytest.fixture
def mac(tmp_path):
    class Fake:
        did, waits, broken, dead, gone = [], [], set(), set(), set()

        def run(self, variant, stage):
            self.did.append((variant.label, stage))
            if variant.label in self.dead:
                return mb.Ran(False, True, ["didn't start"], started=False)
            if (variant.label, stage) in self.broken:
                return mb.Ran(False, variant.label not in self.gone, ["it died"])
            if stage == mb.OPS:
                return mb.Ran(True, True, [f"2026 PASS  scored {PLAIN[variant.label]} of 16, 16 with the harness"], 7.0)
            if stage == mb.PLAIN:
                return mb.Ran(True, True, ["PASS  ops: 15, 15, 15 of 16 (needs 14 every round; model alone 14, 14, 14)"], 7.0)
            return mb.Ran(True, True, SAID[variant.label] if stage == mb.TESTS else REPORT, 7.0)

        def go(self, missing=(), version="v1"):
            self.did = []
            ready = lambda stage: self.waits.append(stage) or True  # noqa: E731
            return mb.sit(MODELS, "usual", mb.Kept(tmp_path / "j.db", dict.fromkeys(mb.NEEDED, version)), self.run, ready, lambda line: None, missing)

        def saved(self):
            with Journal(tmp_path / "j.db") as journal:
                return [e.payload for e in journal.events(kind=mb.RESULT)]
    Fake.did, Fake.waits, Fake.broken, Fake.dead, Fake.gone = [], [], set(), set(), set()
    return Fake()


def test_every_model_sits_the_tests_then_the_best_two_sit_the_harness_beside_the_usual_one(mac):
    good, told = mac.go()
    assert good and told[-1] == "Saved as the baseline."
    assert mac.did == [(m.label, stage) for stage in ("tests", "ops") for m in MODELS] + [
        ("usual", "harness"), ("quick", "harness"), ("quick", mb.PLAIN), ("slow", "harness")]
    assert mac.waits == ["tests"] * 3 + ["ops"] * 3 + ["harness", mb.PLAIN, "harness"], "the model in use is tested where it is, so it waits for nothing"
    [saved] = mac.saved()
    assert saved["in_use"] == "usual" and saved["did_not_start"] == {} and set(saved["harness"]) == {"usual", "quick", "slow"}
    assert saved["harness"]["quick"]["ops"] == {"rounds": [15, 15, 15], "of": 16, "passes": True, "no_reasoning": True}, "with its news score kept"
    assert saved["harness"]["slow"]["ops"]["rounds"] == [15, 15, 14], "no better without reasoning, so not asked again"
    assert any("quick, harness: ops with no reasoning 15, 15, 15 of 16; news" in line for line in told)
    assert saved["harness"]["quick"]["news"] == {"rounds": [5, 4, 4], "of": 7, "passes": False}
    assert next(m for m in saved["models"] if m["label"] == "quick") == {
        "label": "quick", "weights": "x/quick", "right": 75, "total": 88, "seconds": 3.0, "held_gb": 7.0, "ops": 12, "ops_plain": 13}
    assert next(m for m in saved["models"] if m["label"] == "usual")["right"] == 70, "a worse score with no reasoning takes nothing away"


def test_a_model_that_reasoned_past_its_room_is_chosen_on_its_better_ops_score(mac, monkeypatch):
    monkeypatch.setitem(PLAIN, "poor", 15)  # 2 of 16 with reasoning: it never got to answer
    good, told = mac.go()
    assert good and mac.did[-5:] == [("usual", "harness"), ("poor", "harness"), ("poor", mb.PLAIN), ("quick", "harness"), ("quick", mb.PLAIN)]
    assert "poor, ops days: 15 right with no reasoning, 2 with it. The better one counts: 77 of 88" in told
    mac.broken = {("slow", "ops")}
    good, told = mac.go(version="v2")
    assert not good and ("usual", "harness") in mac.did and "Not saved" in told[-1], "a missing ops score is missing"
    one = mb.tested("m", lines(8), None)
    assert mb.fairer(one, []) is None and mb.fairer(one, ["PASS  scored 9 of 16", "PASS  scored 9 of 16"]) is None


def test_a_stop_costs_only_what_was_not_finished(mac):
    mac.broken = {("slow", "harness")}
    good, told = mac.go()
    assert not good and not mac.saved() and "Not saved" in told[-1]
    mac.broken = set()
    assert mac.go()[0] and mac.did == [("slow", "harness")] and len(mac.saved()) == 1
    mac.go(version="v2")
    assert len(mac.did) == 12, "other questions, so the old scores don't count"


def test_a_model_that_will_not_start_is_a_result_and_a_missing_test_is_not(mac):
    mac.dead = {"poor"}
    assert mac.go()[0] and mac.saved()[0]["did_not_start"] == {"poor": "didn't start"}
    mac.dead, mac.broken = set(), {("poor", "tests")}
    assert not mac.go()[0]
    assert not mac.go(missing=["quick: its download didn't finish"])[0]
    assert mb.tested("m", lines(8)[1:], None) is None, "one test short doesn't compare"


def test_it_stops_when_the_usual_model_is_not_back_or_was_not_scored(mac):
    mac.broken, mac.gone = {("slow", "tests")}, {"slow"}
    assert not mac.go()[0] and mac.did == [("usual", "tests"), ("slow", "tests")]
    mac.broken = {("usual", "tests")}
    good, told = mac.go(version="v3")
    assert not good and "nothing to compare" in told[-1] and ("quick", "harness") not in mac.did


def test_each_part_says_how_long_it_took_last_time(tmp_path):
    said, ticks = [], itertools.count(0, 600)
    kept = mb.Kept(tmp_path / "j.db", dict.fromkeys(mb.NEEDED, "v1"))

    def run(variant, stage):
        return mb.Ran(True, True, SAID[variant.label] if stage == mb.TESTS else REPORT if stage == mb.HARNESS else ["PASS  scored 9 of 16"])

    mb.sit(MODELS, "usual", kept, run, lambda stage: True, said.append, clock=lambda: next(ticks))
    assert "usual: tests next. It hasn't been timed before." in said
    said.clear()
    mb.sit(MODELS, "usual", mb.Kept(kept.path, dict.fromkeys(mb.NEEDED, "v2")), run, lambda stage: True, said.append)
    assert "usual: tests next. It took 10 min last time." in said


def test_it_waits_for_the_agents_jobs_and_gives_up_in_the_end():
    slept, answers = [], iter(["news is due", "news is due", None])
    assert mb.wait(lambda need: next(answers), timedelta(hours=2), slept.append, lambda line: None) and slept == [mb.WAIT] * 2
    assert not mb.wait(lambda need: "always", timedelta(hours=2), lambda s: None, lambda line: None)


def test_the_harness_report_is_read_as_it_is_really_written():
    score = harness.Score("ops", 16, (8, 9), (15, 13), ())
    said = [line for line in harness.report("m", [score], 2).splitlines() if any(w in line for w in mt.SCORED)]
    assert mb.jobs(said) == {"ops": {"rounds": [15, 13], "of": 16, "passes": False}}


def test_the_harness_runs_from_what_the_playbook_copies(tmp_path):
    tasks = (ROOT / "mac/ansible/roles/agents/tasks/main.yml").read_text()
    copied = re.search(r"- name: What the harness reads\n.*?loop:\n(.*?)  become", tasks, re.S)[1]
    for src, dest in re.findall(r"src: (\S+), dest: (\S+) \}", copied):
        to = tmp_path / dest / Path(src).name
        to.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if (ROOT / src).is_dir() else shutil.copy)(ROOT / src, to)
    script = (ROOT / "scripts/model-trial.sh").read_text()
    assert "--harness /opt/agent-platform/harness" in script and "{{ deploy_root }}/harness/" in tasks
    command = mb.harness_test("py", tmp_path, 8001)
    assert command[command.index("--base-url") + 1] == "http://127.0.0.1:8001"
    assert mb.harness_test("py", tmp_path, 8001, plain=True)[-3:] == ["--job", "ops", "--plain"]
    assert harness.main([*command[5:], "--private", str(tmp_path / "none"), "--rounds", "1", "--base-url", "http://127.0.0.1:9"]) == 1
    assert {"ops", "news", "model-research"} <= {j.name for j in harness.jobs(tmp_path / "config", tmp_path / "prompts")}
    assert harness.main([*command[5:], "--private", str(tmp_path / "none"), "--check"]) == 0, "needs no model"
    before, first = mb.version(tmp_path), mb.version(tmp_path, mb.TESTS)
    (tmp_path / "config/evals/left-behind.yaml").write_text("version: 1\nloop: {}\nquestion: x\ncases: []\n")
    assert mb.version(tmp_path) != before and mb.version(tmp_path, mb.TESTS) == first, "the first stage never reads it"
    assert harness.main([*command[5:], "--private", str(tmp_path / "none"), "--check"]) == 1
    fair = mb.version(tmp_path, mb.OPS)
    (tmp_path / "prompts/news/new.md").write_text("x")
    assert mb.version(tmp_path, mb.TESTS) != first and mb.version(tmp_path, mb.OPS) == fair
    first = mb.version(tmp_path, mb.TESTS)
    (tmp_path / "prompts/ops/new.md").write_text("x")
    assert mb.version(tmp_path, mb.TESTS) != first and mb.version(tmp_path, mb.OPS) != fair


def test_an_install_leaves_no_old_case_behind():
    tasks = (ROOT / "mac/ansible/roles/agents/tasks/main.yml").read_text()
    clear = tasks.index('path: "{{ deploy_root }}/harness"\n    state: absent')
    assert clear < tasks.index("- name: The folder for the harness's cases") < tasks.index("- name: What the harness reads")


def test_the_first_nights_scores_count_while_the_questions_are_the_same(tmp_path):
    with Journal(tmp_path / "j.db") as journal:
        for at, name in (("2026-12-31T18:21:00.000000+00:00", "a"), ("2026-12-31T23:00:00.000000+00:00", "b")):
            journal.append(mb.ACTOR, mb.PART, {"stage": mb.TESTS, "weights": name, "version": "old"}, at=at)
    def found(name, tests):
        return mb.Kept(tmp_path / "j.db", {mb.TESTS: tests, mb.OPS: "o", mb.HARNESS: "h"}).find(mb.TESTS, name)
    assert found("b", mb.FIRST_NIGHT[0]) is None and found("a", "other questions") is None
    if datetime.now(UTC) < datetime(2027, 1, 7, 18, tzinfo=UTC):
        assert found("a", mb.FIRST_NIGHT[0])
