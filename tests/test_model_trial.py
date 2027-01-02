"""Trying another local model, and always putting the usual one back (decision B219)."""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import tempfile
import signal
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from agent_platform.appliance import render
from agent_platform.evals import ops, replay
from agent_platform.host import job_state, runs
from agent_platform.host import model_trial as mt
from agent_platform.identity import registry
from agent_platform.models import compare

ROOT = Path(__file__).resolve().parent.parent
def _with_candidates() -> Path:
    """The real registry as it stood before the two Qwen3.5 models' trial, when Qwen3 8B was in use, and the others out of the way."""
    text = (ROOT / "config" / "models.yaml").read_text()
    for name, now, then in (("qwen3-8b-4bit", "set up", "in use"), ("ternary-bonsai-2.5-27b", "in use", "watching")):
        head, found, tail = text.partition(f"- id: {name}\n")
        text = head + found + tail.replace(f"status: {now}", f"status: {then}", 1)
    for name in ("qwen3.5-4b-4bit", "qwen3.5-9b-4bit"):
        head, found, tail = text.partition(f"- id: {name}\n")
        text = head + found + tail.replace("status: tried", "status: candidate", 1)
    for name in ("gemma-4-e4b", "gemma-4-12b", "ternary-bonsai-2.5-27b", "ternary-bonsai-2-9b", "minicpm5-2b", "nanbeige4.3-3b"):
        head, found, tail = text.partition(f"- id: {name}\n")
        text = head + found + tail.replace("status: candidate", "status: watching", 1)
    path = Path(tempfile.mkdtemp()) / "models.yaml"
    path.write_text(text)
    return path


MODELS = _with_candidates()
USUAL, NEW = "mlx-community/Qwen3-8B-4bit", "mlx-community/Qwen3.5-4B-MLX-4bit"
VARS = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())
PLIST = plistlib.loads(re.sub(r"\{\{.*?\}\}", lambda m: {"local_model_port": "8000", "homebrew_prefix": "/opt/homebrew"}.get(
    m[0].strip("{} "), USUAL if "variants" in m[0] else "x"),
    (ROOT / "mac/ansible/roles/local_models/templates/vllm.plist.j2").read_text()).encode())


@pytest.fixture(autouse=True)
def signals():
    """The trial stops listening to Ctrl-C at the end, which must not outlast a test."""
    held = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    yield
    for sig, handler in held.items():
        signal.signal(sig, handler)


class FakeProcess:
    code, pid = None, 1

    def poll(self):
        return self.code


class FakeMac:
    """Port 8000 answers while the usual job is loaded, and 8001 while the candidate runs."""

    def __init__(self, dies=False, breaks=None, stuck=0):
        self.did, self.up, self.process = [], True, None
        self.dies, self.breaks, self.stuck = dies, breaks, stuck

    def say(self, line):
        self.did.append(line.split()[0])

    def run(self, command):
        assert not self.up and self.process, "tests run on the candidate alone"
        self.did.append("test")
        if self.breaks:
            raise self.breaks
        return 0

    def start(self, command, log):
        assert not self.up, "two models at once"
        self.did.append("start")
        self.process, self.weights = FakeProcess(), command[2]
        self.process.code = 1 if self.dies else None
        return self.process

    def stop(self, process):
        self.did.append("stop")
        self.process = None

    def loaded(self):
        return self.up

    def unload(self):
        self.did.append("unload")
        self.up = False

    def load(self):
        assert self.process is None, "two models at once"
        if self.stuck:
            self.stuck -= 1
            return
        self.did.append("load")
        self.up = True

    def served(self, port):
        if port == 8000:
            return USUAL if self.up else None
        return self.weights if self.process and self.process.code is None else None

    def hold_alert(self):
        self.did.append("hold")
        return "id"

    def release_alert(self, held, *, back):
        self.did.append("release")
        self.released_back = back

    def note(self, what):
        self.notes = [*getattr(self, "notes", []), what["state"]]

    def sleep(self, seconds):
        pass

    def measure(self, pid):
        self.did.append("Measured")


def run(mac):
    return mt.trial(mac, USUAL, ["vllm", "serve", NEW], [["a"], ["b"]], Path("/x"))


def test_the_candidate_is_tested_alone_and_the_usual_model_comes_back():
    mac = FakeMac(stuck=2)  # launchd refuses twice while the old job is still stopping
    assert run(mac) == (2, True)
    assert [d for d in mac.did if d.islower()] == ["hold", "unload", "start", "test", "test", "stop", "load", "release"]


@pytest.mark.parametrize(("mac", "error"), [
    (FakeMac(dies=True), mt.TrialError), (FakeMac(breaks=KeyboardInterrupt()), KeyboardInterrupt), (FakeMac(breaks=OSError("x")), OSError),
])
def test_the_usual_model_comes_back_whatever_goes_wrong(mac, error):
    with pytest.raises(error):
        run(mac)
    assert mac.up and mac.process is None and mac.did[-2:] == ["release", "PASS"]


def test_the_trial_leaves_a_note_and_the_alert_stays_quiet_a_little_longer(monkeypatch, tmp_path):
    mac = FakeMac()
    run(mac)
    assert mac.notes == ["started", "finished"] and mac.released_back

    sent = []
    monkeypatch.setattr(mt, "_alertmanager", lambda method, path, body=None: sent.append((method, path, body)) or "id")
    real = mt.Mac("nobody", {}, str(tmp_path), print, journal=tmp_path / "journal.db")
    real.note({"state": "started"})
    with mt.Journal(real.journal) as journal:
        assert [(e.actor, e.kind) for e in journal.events(kind="model.trial")] == [(mt.ACTOR, "model.trial")]
    real.release_alert("abc", back=True)
    real.release_alert("abc", back=False)
    (post, _, body), (delete, path, _) = sent
    ends = datetime.fromisoformat(body["endsAt"]) - datetime.fromisoformat(body["startsAt"])
    assert (post, body["id"], ends, delete, path) == ("POST", "abc", mt.SETTLE, "DELETE", "/silence/abc")


def test_if_it_does_not_come_back_the_person_is_told():
    assert run(FakeMac(stuck=10_000)) == (2, False)


def test_only_a_candidate_or_the_model_in_use_can_be_tested():
    assert mt.pick(MODELS, "qwen3.5-4b-4bit")["weights"] == NEW
    assert mt.pick(MODELS, "qwen3-8b-4bit")["weights"] == USUAL
    for refused in ("qwen3-8b-8bit", "gemma-4-e4b", "claude-sonnet-5.6", "nope"):
        with pytest.raises(mt.TrialError):
            mt.pick(MODELS, refused)


def test_the_candidate_gets_the_usual_settings_on_a_port_no_agent_is_sent_to():
    command = mt.candidate_command(PLIST, NEW)
    assert "--language-model-only" not in command and mt.candidate_command(PLIST, f"{mt.TEXT_ONLY}2-9B-mlx-2bit")[-1] == "--language-model-only"
    usual = PLIST["ProgramArguments"]
    assert [(a, b) for a, b in zip(usual, command, strict=True) if a != b] == [(USUAL, NEW), ("8000", "8001")]
    assert VARS["local_model_port"] == 8000 != mt.PORT
    assert str(mt.PORT) not in str(render.litellm_config(registry.load()))
    assert mt.LABEL == f"{VARS['launchd_prefix']}.vllm"
    with pytest.raises(mt.TrialError):
        mt.candidate_command(PLIST | {"ProgramArguments": ["vllm", "chat"]}, NEW)


def test_the_alert_it_holds_back_is_a_real_one():
    rules = [r for p in (ROOT / "mac/monitoring/rules").glob("*.yml") for g in yaml.safe_load(p.read_text())["groups"] for r in g["rules"]]
    [rule] = [r for r in rules if r.get("alert") == "ScrapeTargetDown"]
    assert "vllm" in rule["expr"]


def installed(tmp_path):
    """The Mac's launchd files, as the playbook would write their times."""
    for template in ROOT.glob("mac/ansible/roles/*/templates/*.plist.j2"):
        name = template.name.removesuffix(".plist.j2")
        if name in mt.MODEL_JOBS:
            times = plistlib.loads(re.sub(r"\{\{.*?\}\}", "1", template.read_text()).encode())["StartCalendarInterval"]
            (tmp_path / f"dev.agent-platform.{name}.plist").write_bytes(plistlib.dumps({"StartCalendarInterval": times}))
    return mt.schedule(tmp_path, ROOT / "config" / "news.yaml")


@pytest.mark.parametrize(("when", "due"), [
    (datetime(2026, 12, 26, 9, 30, tzinfo=UTC), "crazy-dave"),  # Saturday's hunt may still be going
    (datetime(2026, 12, 26, 11, tzinfo=UTC), None),             # so a Saturday afternoon is free
    (datetime(2026, 12, 25, 19, 30, tzinfo=UTC), None),
    (datetime(2026, 12, 25, 23, 45, tzinfo=UTC), "eval-ops"),   # tonight's tests, seen from the day before
    (datetime(2026, 12, 27, 6, tzinfo=UTC), "digest"),          # Sunday 07:00
    (datetime(2027, 1, 1, 9, tzinfo=UTC), "architecture-scout"),
    (datetime(2027, 6, 2, 8, 30, tzinfo=UTC), "model-scout"),   # 09:30 in the summer, in London
])
def test_a_trial_keeps_clear_of_what_is_scheduled(tmp_path, when, due):
    found = mt.clash(installed(tmp_path), when)
    assert (found is None) if due is None else (due in found)


def test_every_timed_job_says_whether_it_needs_the_model():
    """A new job that is in neither list could be left without the model in the middle of a trial."""
    timed = {p.name.removesuffix(".plist.j2") for p in ROOT.glob("mac/ansible/roles/*/templates/*.plist.j2")
             if "StartCalendarInterval" in p.read_text()}
    assert timed == set(mt.MODEL_JOBS) | mt.OTHER_JOBS and not set(mt.MODEL_JOBS) & mt.OTHER_JOBS


def test_a_job_that_has_finished_no_longer_holds_the_model_and_one_still_running_does(tmp_path):
    slots, ten = installed(tmp_path), datetime(2027, 1, 1, 10, 43, tzinfo=UTC)
    assert "architecture-scout is due" in mt.clash(slots, ten)
    asked = []
    assert mt.clash(slots, ten, over=lambda name, since: asked.append((name, since.hour)) or True) is None
    assert asked == [("architecture-scout", 10)]
    later = datetime(2027, 1, 1, 13, tzinfo=UTC)  # past the hours it was allowed
    assert "architecture-scout is running" in mt.clash(slots, later, running=lambda name: name == "architecture-scout")
    # A job that is still to come is not over, whatever the log says, and the digests can't be asked.
    assert "architecture-scout" in mt.clash(slots, datetime(2027, 1, 1, 9, tzinfo=UTC), over=lambda *a: True)
    assert "digest" in mt.clash(slots, datetime(2026, 12, 27, 7, 30, tzinfo=UTC), over=lambda *a: True)


def test_only_a_run_since_it_was_due_that_ended_well_counts_as_finished(tmp_path):
    log, due = tmp_path / "jobs.log", datetime(2027, 1, 1, 10, tzinfo=UTC)

    def ran(at, seconds, exit=0, job="scout"):
        log.write_text("cut in half}\n" + runs.line(job, "mac", at, seconds, 0, 0, exit))
        return job_state.finished_since("scout", due, log)

    assert ran(due + timedelta(minutes=24), 1437)
    assert not ran(due + timedelta(minutes=24), 1437, exit=1), "it will be tried again"
    assert not ran(due + timedelta(minutes=1), 900), "that run began before this one was due"
    assert not ran(due + timedelta(minutes=24), 1437, job="other")
    assert not job_state.finished_since("scout", due, tmp_path / "none")
    assert job_state.is_running("\tstate = running\n") and not job_state.is_running("\tstate = not running\n")


def test_no_timed_jobs_found_means_no_trial(tmp_path):
    with pytest.raises(mt.TrialError):
        mt.schedule(tmp_path, ROOT / "config" / "news.yaml")


def test_it_finds_the_servers_own_python(tmp_path):
    server = tmp_path / "vllm"
    server.write_text("#!/opt/homebrew/x/bin/python3.12\nimport sys\n")
    assert mt.server_python(server) == "/opt/homebrew/x/bin/python3.12"
    inner = tmp_path / "libexec" / "bin"
    inner.mkdir(parents=True)
    (inner / "python").touch()
    server.write_text(f'#!/bin/bash\nexec "{inner}/vllm" "$@"\n')
    assert mt.server_python(server) == str(inner / "python")
    server.write_text("#!/bin/bash\necho hello\n")
    with pytest.raises(mt.TrialError, match="Nothing was changed"):
        mt.server_python(server)


def test_the_baseline_is_the_model_in_use_and_any_still_in_the_running():
    found = mt.plan(ROOT / "config/models.yaml", mt.BASELINE, "prism-ml/Ternary-Bonsai-2.5-27B-mlx-2bit")
    assert {v.label for v in found} == {"ternary-bonsai-2.5-27b"}, "nothing new is agreed for a trial"
    assert all(compare.LABEL.match(v.label) for v in found)


def test_the_rounds_are_built_from_the_registry():
    first = mt.plan(MODELS, "first", USUAL)
    assert [v.label for v in first] == ["qwen3-8b-4bit", "qwen3.5-4b-4bit", "qwen3.5-9b-4bit"]
    second = mt.plan(MODELS, "second", USUAL)
    assert [v.label for v in second] == [*(f"{v.label}.think" for v in first), "qwen3-8b-4bit.share-0.3"]
    assert all(compare.LABEL.match(v.label) for v in first + second)
    trimmed = mt.candidate_command(PLIST, USUAL, "0.3")
    assert trimmed[trimmed.index(mt.SHARE_FLAG) + 1] == "0.3"


def test_a_model_that_did_not_start_says_the_real_reason(tmp_path):
    """As the server wrote it on 1 January 2027: its last error only points back to the one that matters."""
    log = tmp_path / "log"
    log.write_text("ValueError: an older run\n")
    start = log.stat().st_size
    with log.open("a") as out:
        out.write("(EngineCore pid=1) ERROR 01-01 [core.py:1808] ValueError: not enough Metal memory for KV cache. model_memory=9.1GB\n"
                  "(APIServer pid=2) RuntimeError: Engine core initialization failed. See root cause above. Failed core proc(s): {}\n")
    assert mt.why(log, start) == "ValueError: not enough Metal memory for KV cache. model_memory=9.1GB"
    log.write_text("RuntimeError: failed. See root cause above.\n")
    assert mt.why(log, 0).startswith("RuntimeError") and not mt.why(log, log.stat().st_size)


def test_a_test_can_add_its_line_to_the_log_of_what_each_job_used(monkeypatch, tmp_path):
    """The logs' folder is open to one group, and a run without it printed "not measured" (B250)."""
    import pwd

    monkeypatch.setattr(mt.runs, "LOG", tmp_path / "jobs.log")
    mac = mt.Mac(pwd.getpwuid(os.getuid()).pw_name, {}, str(tmp_path), lambda line: None)
    assert mac._as_user()["extra_groups"] == [tmp_path.stat().st_gid]
    monkeypatch.setattr(mt.runs, "LOG", tmp_path / "none" / "jobs.log")
    assert mac._as_user()["extra_groups"] == []


def test_an_option_of_the_usual_model_is_not_passed_to_one_that_does_not_know_it():
    usual = PLIST | {"ProgramArguments": [*PLIST["ProgramArguments"], mt.NO_EYES]}
    assert mt.NO_EYES not in mt.candidate_command(usual, NEW)
    assert mt.candidate_command(usual, f"{mt.TEXT_ONLY}2-9B-mlx-2bit").count(mt.NO_EYES) == 1


@pytest.mark.parametrize(("name", "dies"), [("first", False), ("second", False), ("first", True)])
def test_a_round_runs_each_in_turn_and_says_how_it_went(name, dies, monkeypatch, tmp_path, capsys):
    class Round(FakeMac):
        scored: list[str] = []
        held_gb = None

        def run(self, command):
            self.scored.append(f"PASS  scored {len(self.scored)}")
            return 0

        def usual_pid(self):
            return 7

        def clash(self, slots):
            return None

    mac = Round(dies=dies)
    plist = tmp_path / "vllm.plist"
    plist.write_bytes(plistlib.dumps(PLIST | {"UserName": "p", "WorkingDirectory": str(tmp_path)}))
    monkeypatch.setattr(mt, "PLIST", plist)
    monkeypatch.setattr(mt, "Mac", lambda *a, **k: mac)
    monkeypatch.setattr(mt, "schedule", lambda daemons, config: [])
    monkeypatch.setattr(mt, "server_python", lambda path: "py")
    monkeypatch.setattr(mt.signal, "signal", lambda *a: signal.SIG_DFL)
    monkeypatch.setattr(mt.shutil, "disk_usage", lambda path: argparse.Namespace(free=1e12))
    words = [w for n in ("config", "prompts", "cases", "journal") for w in (f"--{n}", "/x")]
    assert mt.main([name, "--models", str(MODELS), *words]) == int(dies)
    told = capsys.readouterr().out
    assert mac.up and "--- Summary" in told
    for variant in mt.plan(MODELS, name, USUAL):
        assert f"{variant.label}: " in told
    assert ("didn't start" in told) is dies


def test_the_tests_are_started_where_the_code_is(tmp_path):
    """The first trial on the Mac started them in the platform user's home, where `-m` finds nothing."""
    assert (mt.CODE / "agent_platform" / "host" / "model_trial.py").exists()
    said = []
    mac = mt.Mac("nobody", dict(os.environ), str(tmp_path), said.append)
    mac._as_user = lambda: {"cwd": str(tmp_path)}
    assert mac.run([sys.executable, "-c", "import os; print(os.getcwd())"]) == 0
    assert said == [str(mt.CODE)] and mac.scored == []
    assert mac.run([sys.executable, "-E", "-s", "-m", "agent_platform.models.compare", "--help"]) == 0


def test_a_test_that_dies_is_named_in_the_summary(tmp_path):
    mac = mt.Mac("nobody", dict(os.environ), str(tmp_path), lambda line: None)
    mac._as_user = dict
    assert mac.run([sys.executable, "-c", "raise SystemExit('No module named x')"]) == 1
    assert mac.scored == ["not scored: No module named x"]


def test_memory_is_added_up_over_the_server_and_its_workers():
    rows = [["PID", "MEM"], ["10", "4500M+"], ["11", "1.5G"], ["12", "900K"], ["99", "8G"]]
    assert mt.total_gb(rows, {"10", "11"}) == 6.0 and mt.total_gb(rows, {"5"}) is None


def test_thinking_gets_room_and_its_reasoning_is_taken_off(monkeypatch):
    model, sent = replay.LocalModel(think=True), []

    def post(path, body):
        if path == "/tokenize":
            return {"count": 6000}
        sent.append(body)
        return {"choices": [{"message": {"content": "let me see</think>\n{}"}, "finish_reason": "stop"}]}

    monkeypatch.setattr(model, "_post", post)
    answer = model.chat({"max_tokens": 600, "messages": [{"content": "s"}, {"content": "u"}]})
    assert answer["choices"][0]["message"]["content"] == "{}"
    assert sent[0]["max_tokens"] == replay.WINDOW - replay.SPARE_TOKENS - 6000
    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": True}


def test_a_candidate_sits_every_test_and_its_scores_stay_out_of_grafana():
    args = argparse.Namespace(**{n: Path(f"/{n}") for n in ("config", "prompts", "cases", "journal")}, model="first")
    new = mt.Variant("new", "w", 1.0)
    every = mt.tests_for("py", new, mt.PORT, args)
    assert [c[4] for c in every] == ["agent_platform.models.compare", "agent_platform.evals.ops", "agent_platform.evals.readers"]
    assert all(any(":8001" in w for w in c) and "/journal" in c and "--textfile-dir" not in c and "--tag" not in c for c in every)
    assert [c[4] for c in mt.tests_for("py", new, 8000, args, general_only=True)] == ["agent_platform.models.compare"]
    [thinking] = mt.tests_for("py", mt.Variant("new", "w", 1.0, think=True), mt.PORT, args)
    assert thinking[4] == "agent_platform.evals.ops" and "--think" in thinking and thinking[-2:] == ["--tag", "thinking"]
    [plain] = mt.tests_for("py", new, mt.PORT, args, plain_ops=True)
    assert plain[4] == "agent_platform.evals.ops" and "--plain" in plain and "--think" not in plain
    for name in ("ops", "readers"):
        assert (ROOT / "config" / f"{name}-eval.yaml").exists()


def test_a_trial_is_not_mistaken_for_a_bad_night():
    """The nightly alert compares a model only with itself."""
    def night(model, *failed):
        return {"agent": "ops", "route": "local", "model": model, "cases": [{"id": "a", "sha256": "1", "failed": list(failed)}]}
    bad = [ops.Result("a", "1", ("x",), "", 1.0)]
    assert ops.slipped(bad, "local", [night("usual"), night("usual"), night("new", "x")], weights="usual") == []
    assert ops.slipped(bad, "local", [night("usual"), night("usual"), night("usual", "x")], weights="usual") == ["a"]


def test_the_script_uses_the_deployed_files():
    text = (ROOT / "scripts" / "model-trial.sh").read_text()
    assert "agent_platform.host.model_trial" in text and "/opt/agent-platform/venv/bin/python" in text
    tasks = (ROOT / "mac/ansible/roles/agents/tasks/main.yml").read_text()
    assert "src: config/models.yaml, dest: runtime/config/" in tasks
