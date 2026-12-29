"""The model retest (B280)."""

import argparse
import json
import plistlib
import signal
from pathlib import Path

from agent_platform.evals import platform_questions as pq
from agent_platform.evals import questions
from agent_platform.host import model_trial as mt

ROOT = Path(__file__).parents[1]


class Model:
    """Picks nothing and says it doesn't know, and can stop part way."""

    def __init__(self, stop_after=None):
        self.asked, self.stop_after = 0, stop_after

    def chat(self, body):
        if self.asked == self.stop_after:
            raise KeyboardInterrupt
        self.asked += 1
        said = {"parts": []} if "Name the parts" in body["messages"][0]["content"] else {"answers": False}
        return {"choices": [{"message": {"content": json.dumps(said)}}]}


def test_there_are_136_questions_over_all_nine_domains():
    cases = pq.cases(ROOT)
    assert len(cases) == 136 and len({name for name, *_ in cases}) == 9
    assert sum(not case.parts for *_, case in cases) >= 34


def test_a_run_that_stops_carries_on_where_it_was(tmp_path):
    whole = Model()
    text = pq.sit(ROOT, ROOT / "prompts", whole, tmp_path, lambda _: None)
    assert "RETEST  right 34, to mark 0, wrong 0, didn't know 102, of 136 (pass 119" in text
    assert not any(words in line for line in text.splitlines()[:-1] for words in mt.SCORED)
    part = tmp_path / "again"
    part.mkdir()
    try:
        pq.sit(ROOT, ROOT / "prompts", Model(stop_after=50), part, lambda _: None)
    except KeyboardInterrupt:
        pass
    rest = Model()
    pq.sit(ROOT, ROOT / "prompts", rest, part, lambda _: None)
    assert rest.asked == whole.asked - 50


def test_the_retest_runs_three_models_and_skips_one_already_scored(monkeypatch, tmp_path, capsys):
    usual = "mlx-community/Qwen3-8B-4bit"
    assert [v.label for v in mt.plan(ROOT / "config/models.yaml", "retest", usual)] == [
        "qwen3-8b-4bit", "gemma-4-e4b", "gemma-4-12b"]
    (tmp_path / "retest/gemma-4-e4b").mkdir(parents=True)
    (tmp_path / "retest/gemma-4-e4b/result.txt").write_text("RETEST  right 1\n")
    ran = []

    class Mac:
        scored: list[str] = []
        held_gb = None

        def say(self, line):
            pass

        def __init__(self, *a, **k):
            pass

        def served(self, port):
            return usual

        def run(self, command):
            ran.append(command)
            return 0

        def usual_pid(self):
            return None

    def candidate(mac, variant, plist, args, *, everything, retest=None):
        ran.append(mt.tests_for("py", variant, 8001, args, retest=retest)[0])
        return True, True, [variant.label]

    real = mt.run_variant
    plist = tmp_path / "vllm.plist"
    plist.write_bytes(plistlib.dumps({"ProgramArguments": ["vllm", "serve", usual], "UserName": "p",
                                      "WorkingDirectory": str(tmp_path), "EnvironmentVariables": {}}))
    monkeypatch.setattr(mt, "PLIST", plist)
    monkeypatch.setattr(mt, "Mac", Mac)
    monkeypatch.setattr(mt, "schedule", lambda daemons, config: [mt.Slot("eval-ops", {"Hour": h, "Minute": 0}, 1) for h in range(24)])
    monkeypatch.setattr(mt, "server_python", lambda path: "py")
    monkeypatch.setattr(mt, "run_variant", lambda mac, v, *a, **k: (candidate if v.weights != usual else real)(mac, v, *a, **k))
    monkeypatch.setattr(mt.signal, "signal", lambda *a: signal.SIG_DFL)
    monkeypatch.setattr(mt.shutil, "disk_usage", lambda path: argparse.Namespace(free=1e12))
    words = [w for n in ("config", "prompts", "cases", "journal") for w in (f"--{n}", "/x")]
    assert mt.main(["retest", "--models", str(ROOT / "config/models.yaml"), *words]) == 0
    outs = [Path(c[c.index("--out") + 1]).name for c in ran if "--out" in c]
    assert outs == ["qwen3-8b-4bit", "gemma-4-12b"]
    told = capsys.readouterr().out
    assert "gemma-4-e4b: done in an earlier run" in told and "retest-to-mark.txt" in told


def test_every_line_of_what_a_thing_does_not_do_says_not_itself():
    """A model that copies one line must not turn a "does not" into a "does"."""
    part = questions.file_parts(ROOT, "local-model")["not-harness"]
    assert "It does not:" not in part
    assert part.count("It does not ") >= 2
