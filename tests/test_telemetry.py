"""What each job and part used (B250, B251), and the day's summary in the journal (B253)."""

from __future__ import annotations

import ast
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from agent_platform.agents.ops import evidence
from agent_platform.host import runs, telemetry, telemetry_day
from agent_platform.host.telemetry import Containers, Sampler, Service, Unread
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
ROLES = ROOT / "mac" / "ansible" / "roles"
NOW = datetime(2026, 12, 26, 3, 5, tzinfo=UTC)
DAY = date(2026, 12, 25)


@pytest.fixture
def log(tmp_path) -> Path:
    path = tmp_path / "jobs.log"
    path.touch()
    return path


# --- B250: one line for each run ----------------------------------------------------------------


def test_no_module_hides_what_it_imported():
    """A function called `runs` once hid the `runs` that measures a job, so the job crashed as it started (B250).
    The other tests call `main` themselves, which skips that line."""
    hidden = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        body = ast.parse(path.read_text()).body
        imported = {(a.asname or a.name).split(".")[0] for n in body if isinstance(n, ast.Import | ast.ImportFrom) for a in n.names}
        made = [n.name for n in body if isinstance(n, ast.FunctionDef | ast.ClassDef | ast.AsyncFunctionDef)]
        made += [x.id for n in body if isinstance(n, ast.Assign) for x in n.targets if isinstance(x, ast.Name)]
        hidden += [f"{path.name}: {name}" for name in made if name in imported]
    assert not hidden


def test_the_lock_test_starts_the_way_launchd_starts_it():
    done = subprocess.run([sys.executable, "-m", "agent_platform.host.chaos", "--help"], capture_output=True, text=True, check=False,
                          env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    assert done.returncode == 0, done.stderr


def test_every_timed_job_is_measured_under_its_own_name():
    """A new job on a timetable has to run its main through `measured`, or nobody sees what it costs."""
    seen = set()
    for path in ROLES.glob("*/templates/*.plist.j2"):
        text = path.read_text()
        if "<key>StartCalendarInterval</key>" not in text and "<key>StartInterval</key>" not in text:
            continue
        job = path.name.removesuffix(".plist.j2")
        module = re.search(r"<string>agent_platform\.([a-z_.]+)</string>", text)[1]
        source = (ROOT / "src" / "agent_platform" / f"{module.replace('.', '/')}.py").read_text()
        assert re.search(r"measured\([^\n]*" + re.escape(f'"{job}"'), source), f"{job}: run it through runs.measured"
        seen.add(job)
    assert {"backup", "investment-check", "practice-orders", "attest", "heartbeat", "telemetry-day"} <= seen


def test_a_run_leaves_one_line_with_its_time_use_and_exit_code(log):
    def main() -> int:
        subprocess.run([sys.executable, "-c", "x = bytearray(80_000_000); sum(range(3_000_000))"], check=True)
        return 3

    assert runs.measured("backup", main, log) == 3
    [run] = [json.loads(line) for line in log.read_text().splitlines()]
    assert (run["job"], run["where"], run["exit"]) == ("backup", "mac", 3)
    assert run["cpu_seconds"] > 0 and run["memory_mb"] > 70, "what it started counts too"
    assert datetime.fromisoformat(run["at"]).tzinfo


def test_measuring_never_changes_how_a_job_ends(log, tmp_path, capsys):
    def leaves(code):
        def main():
            raise SystemExit(code)
        return main

    for given, exit_code in ((0, 0), (2, 2), ("no such file", 1), (None, 0)):
        with pytest.raises(SystemExit) as stopped:
            runs.measured("x", leaves(given), log)
        assert stopped.value.code == given
        assert json.loads(log.read_text().splitlines()[-1])["exit"] == exit_code
    with pytest.raises(ZeroDivisionError):
        runs.measured("x", lambda: 1 // 0, log)
    assert json.loads(log.read_text().splitlines()[-1])["exit"] == 1

    missing = tmp_path / "not-made.log"
    assert runs.measured("x", lambda: 0, missing) == 0
    assert not missing.exists(), "made by a job that runs as root, it would shut the others out"
    assert "not measured" in capsys.readouterr().err


def test_a_test_run_by_hand_says_that_not_being_measured_is_fine(tmp_path, monkeypatch, capsys):
    def refuse(*_):
        raise PermissionError

    monkeypatch.setattr(runs, "append", refuse)
    assert runs.measured("x", lambda: 0, tmp_path / "jobs.log") == 0
    said = capsys.readouterr().err
    assert "by hand, that's fine" in said and "PermissionError" not in said


def test_a_line_never_looks_like_an_error_to_the_ops_digest():
    line = runs.line("chaos", "container", NOW, 1, 1, 1, 1)
    words = re.search(r'\(\?i\)\((.+)\)"', evidence.ERRORS)[1]
    assert not re.search(words, line, re.IGNORECASE)


# --- B251: the graphics chip, containers and always-on programs -----------------------------------

IOREG = '''+-o AGXAcceleratorG17G  <class AGXAcceleratorG17G, id 0x100000abc, registered, matched, active, busy 0 (0 ms), retain 90>
    {
      "PerformanceStatistics" = {"In use system memory (driver)"=0,"Alloc system memory"=9000000000,"Tiler Utilization %"=12,"Renderer Utilization %"=40,"In use system memory"=5368709120,"Device Utilization %"=41}
      "model" = "Apple M6"
    }
'''


def test_the_graphics_chip_is_read_from_macos():
    assert telemetry.graphics(lambda *a: IOREG) == (0.41, 5368709120.0)
    with pytest.raises(Unread):
        telemetry.graphics(lambda *a: "")


def stats(cpu: float, memory: int, files: int = 0) -> dict:
    return {"cpu_stats": {"cpu_usage": {"total_usage": int(cpu * 1e9)}},
            "memory_stats": {"usage": memory + files, "stats": {"inactive_file": files}, "limit": 128 * runs.MB}}


def listed(key: str, service: str, project: str = "agents", one_run: bool = False, began: int = 1000) -> dict:
    return {"Id": key, "Names": [f"/{project}-{service}-1"], "Created": began, "Labels": {
        "com.docker.compose.project": project, "com.docker.compose.service": service,
        "com.docker.compose.oneoff": "True" if one_run else "False"}}


def test_a_container_that_ran_once_gets_a_line_with_its_most_memory(tmp_path, log):
    answers: dict = {}
    sampler = Sampler(tmp_path, log, lambda q: answers[q.split("?")[0]], print, chip=lambda: (0.5, None), programs=list)
    ops, chaos = listed("a", "ops"), listed("b", "chaos", one_run=True)
    for now, there, use in ((1010.0, [ops, chaos], stats(1, 50 * runs.MB, files=900)), (1020.0, [ops, chaos], stats(4, 20 * runs.MB)),
                            (1030.0, [ops], None)):
        answers.update({"/containers/json": there, "/containers/a/stats": stats(9, 30 * runs.MB), "/containers/b/stats": use})
        sampler.look(now)
    [run] = [json.loads(line) for line in log.read_text().splitlines()]
    assert run == {"at": "1970-01-01T00:17:00+00:00", "job": "chaos", "where": "container", "seconds": 20.0,
                   "cpu_seconds": 4.0, "memory_mb": 50.0, "exit": None}
    text = (tmp_path / "telemetry_containers.prom").read_text()
    assert 'platform_container_memory_bytes{container="agents-ops"} 31457280.0' in text and "chaos" not in text


def test_a_container_that_ends_between_two_questions_is_no_trouble():
    answers = {"/containers/json": [listed("a", "ops")], "/containers/a/stats": None}
    seen: list = []
    assert Containers(lambda q: answers[q.split("?")[0]], seen.append).look(5.0) == [] and not seen


def test_one_part_that_cant_be_read_hides_nothing_else_and_shows_no_old_figures(tmp_path, log):
    said: list[str] = []
    working = {"docker": True}

    def ask(question: str):
        if not working["docker"]:
            raise Unread("Docker: ConnectionRefusedError")
        return [listed("a", "ops")] if question == "/containers/json" else stats(1, runs.MB)

    sampler = Sampler(tmp_path, log, ask, said.append, chip=lambda: (0.2, 7.0),
                      programs=lambda: [Service("vllm", 60.0, 5e9)])
    sampler.look(100.0)
    working["docker"] = False
    sampler.look(110.0)
    sampler.look(120.0)
    assert not (tmp_path / "telemetry_containers.prom").exists()
    assert "platform_gpu_busy_ratio 0.2" in (tmp_path / "telemetry_graphics.prom").read_text()
    assert 'platform_service_memory_bytes{service="vllm"}' in (tmp_path / "telemetry_services.prom").read_text()
    times = (tmp_path / "telemetry.prom").read_text()
    assert 'part="containers"} 100.0' in times and 'part="graphics"} 120.0' in times
    working["docker"] = True
    sampler.look(130.0)
    assert said == ["containers: not measured (Docker: ConnectionRefusedError)", "containers: measured again"]


def test_a_part_that_has_never_worked_counts_as_very_old(tmp_path, log):
    """After a restart too, so that a part that breaks with an update still raises the alert."""
    def broken():
        raise Unread("no such chip")

    Sampler(tmp_path, log, lambda q: [], lambda text: None, chip=broken, programs=list).look(50.0)
    assert 'part="graphics"} 0.0' in (tmp_path / "telemetry.prom").read_text()


@pytest.mark.parametrize("text, seconds", [("0:05.32", 5.32), ("123:45.67", 7425.67), ("01:02:03", 3723), ("2-01:02:03", 176523)])
def test_processor_time_as_ps_prints_it(text, seconds):
    assert telemetry.cpu_time(text) == pytest.approx(seconds)


def test_an_always_on_program_counts_with_everything_it_started(tmp_path):
    for name, job in (("vllm", {"KeepAlive": True}), ("colima", {"KeepAlive": True}), ("issuer", {"KeepAlive": True}),
                      ("backup", {"KeepAlive": {"SuccessfulExit": False}})):
        (tmp_path / f"dev.agent-platform.{name}.plist").write_bytes(plistlib.dumps(job))
    names = telemetry.always_on(tmp_path)
    assert names == ["issuer", "vllm"]

    def run(*argv: str) -> str:
        if argv[0] == "/bin/ps":
            return "    1     0   0:09.00\n  300     1   1:00.00\n  301   300   0:30.00\n  302   301   0:01.50\n  900     1   0:07.00\n"
        if argv[-1].endswith(".vllm"):
            return "system/dev.agent-platform.vllm = {\n\tstate = running\n\tpid = 300\n}"
        raise Unread("launchctl: CalledProcessError")

    assert telemetry.services(names, run, lambda pid: float(pid)) == [Service("vllm", 91.5, 903.0)]
    with pytest.raises(Unread):
        telemetry.services(["issuer"], run, float)


@pytest.mark.skipif(sys.platform != "darwin", reason="asks macOS itself")
def test_macos_tells_us_what_a_process_holds():
    held = bytearray(os.urandom(1 << 20) * 200)
    assert 200e6 < telemetry.footprint(os.getpid()) < 2e9 and held
    assert telemetry.command("/bin/ps", "-axo", "pid=,ppid=,time=")


def test_a_real_container_is_measured(tmp_path, log):
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, check=False).returncode:
        if os.environ.get("CI") == "true":
            pytest.fail("docker must be available in CI to measure a container")
        pytest.skip("docker not available")
    image = yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]["chaos"]["image"]
    name = f"telemetry-{uuid.uuid4().hex[:8]}"
    ended: list = []
    containers = Containers(telemetry.docker(Path("/var/run/docker.sock")), ended.append)
    subprocess.run(["docker", "run", "--detach", "--rm", "--name", name, "--memory", "256m",
                    "--label", f"com.docker.compose.service={name}", "--label", "com.docker.compose.oneoff=True", image,
                    "python", "-c", "import time; x = bytearray(100_000_000); sum(range(20_000_000)); time.sleep(4)"],
                   check=True, capture_output=True, timeout=300)
    for _ in range(60):
        containers.look(time.time())
        if any(c.name == name for c in ended):
            break
        time.sleep(0.5)
    [c] = [c for c in ended if c.name == name]
    assert 95e6 < c.peak < 200e6 and c.limit == 256 * runs.MB and c.cpu_seconds > 0.1 and 2 < c.seen - c.began < 30


# --- B253: the day in the journal -----------------------------------------------------------------


def answers(measured: float = 288.0):
    def prometheus(query: str, at: datetime):
        assert at == datetime(2026, 12, 26, tzinfo=UTC), "a whole day, asked at its end"
        for words, rows in (
            ("telemetry_sampled", [({"part": p}, measured) for p in telemetry.PARTS]),
            ("max_over_time(platform_gpu_busy", [({}, 0.98)]), ("avg_over_time(platform_gpu_busy", [({}, 0.1234)]),
            ("platform_gpu_memory", [({}, 5000 * runs.MB)]),
            ("platform_container_cpu", [({"container": "appliance-envoy"}, 120.0)]),
            ("platform_container_memory_limit", [({"container": "appliance-envoy"}, 256 * runs.MB)]),
            ("platform_container_memory_bytes", [({"container": "appliance-envoy"}, 40 * runs.MB)]),
            ("envoy_http_ext_authz_ok", [({}, 1443.2)]),
        ):
            if words in query:
                return rows
        return []

    def loki(query: str, at: datetime):
        who = {"attributes_agent": "spiffe://platform/agent/ops", "attributes_listener": "services", "attributes_host": "services"}
        return [(who, 1440.0)] if '"gateway-allowed"' in query else []
    return prometheus, loki


def ran(log: Path, *, day: str = "2026-12-25", exit_code: int = 0, seconds: float = 10.0) -> None:
    runs.append(runs.line("backup", "mac", datetime.fromisoformat(f"{day}T03:30:00+00:00"), seconds, 2, 50 * runs.MB, exit_code), log)


def test_the_day_is_written_once_with_what_was_measured(tmp_path, log):
    ran(log)
    ran(log, exit_code=1, seconds=30.0)
    ran(log, day="2026-12-26")  # not over yet
    with log.open("a") as f:
        f.write('{"at": "2026-12-25T04:00\n')  # a power cut
    with Journal(tmp_path / "journal.db") as journal:
        prometheus, loki = answers()
        ask = lambda q, at: prometheus(q, at) if at.day == 26 else []  # noqa: E731 - older days hold nothing
        assert telemetry_day.run(journal, NOW, ask, lambda q, at: loki(q, at), log) == ["2026-12-25"]
        assert telemetry_day.run(journal, NOW, ask, loki, log) == []
        [event] = journal.events(kind="telemetry.day")
    day = event.payload
    assert day["measured"] == {"graphics": 1.0, "containers": 1.0, "services": 1.0}
    assert day["jobs"] == [{"job": "backup", "where": "mac", "runs": 2, "not_ok": 1, "seconds": 40.0,
                            "longest_seconds": 30.0, "cpu_seconds": 4.0, "peak_mb": 50.0}]
    assert day["graphics"] == {"average_busy": 0.123, "peak_busy": 0.98, "peak_mb": 5000.0}
    assert day["containers"] == [{"container": "appliance-envoy", "cpu_seconds": 120.0, "average_mb": 40.0, "peak_mb": 40.0, "limit_mb": 256.0}]
    assert day["gateway"] == {"allowed": [{"agent": "ops", "listener": "services", "host": "services", "requests": 1440}],
                              "refused": [], "allowed_by_envoys_count": 1443}


def test_a_day_with_nothing_measured_is_left_out_and_not_called_quiet(tmp_path, log):
    prometheus, loki = answers(measured=0.0)
    assert telemetry_day.summary(DAY, prometheus, loki, []) is None
    assert telemetry_day.summary(DAY, answers(measured=72.0)[0], loki, [])["measured"]["graphics"] == 0.25


def test_no_answer_from_the_log_store_writes_nothing_so_it_is_tried_again(tmp_path, log):
    def down(query: str, at: datetime):
        raise telemetry_day.DayError("port 3100 could not be asked")

    ran(log)
    with Journal(tmp_path / "journal.db") as journal:
        with pytest.raises(telemetry_day.DayError):
            telemetry_day.run(journal, NOW, lambda q, at: [], down, log)
        assert not list(journal.events())


def test_the_summary_runs_after_midnight_utc_and_before_the_backup():
    def at(role: str, job: str) -> timedelta:
        text = (ROLES / role / "templates" / f"{job}.plist.j2").read_text()
        text = re.sub(r"\{%.*?%\}", "", re.sub(r"\{\{.*?\}\}", "x", text))
        when = plistlib.loads(text.encode())["StartCalendarInterval"]
        return timedelta(hours=when["Hour"], minutes=when["Minute"])

    assert timedelta(hours=1) < at("monitoring", "telemetry-day") < at("backup", "backup")


def test_the_log_is_there_before_any_job_needs_it_and_shipped_with_the_rest():
    tasks = yaml.safe_load((ROLES / "monitoring/tasks/main.yml").read_text())
    [made] = [t["ansible.builtin.file"] for t in tasks if "jobs.log" in str(t.get("ansible.builtin.file", ""))]
    assert made["state"] == "touch" and made["owner"] == "{{ platform_user }}"
    assert str(runs.LOG) == "/var/log/agent-platform/jobs.log"
    assert "/host/log/*.log" in (ROOT / "mac/monitoring/config.alloy").read_text()


def _runs(*hours: float, seconds: float = 10.0, at: datetime = NOW) -> list[tuple[datetime, float]]:
    """Runs that ended well this many hours before `at`."""
    return [(at - timedelta(hours=h), seconds) for h in hours]


def _figures(found) -> dict[tuple[str, str], float]:
    return {(g.name, g.labels["task"]): g.value for g in found}


def test_a_job_is_watched_once_its_runs_show_a_rhythm():
    daily = _runs(*range(0, 24 * 9, 24))  # nine runs, a day apart
    asked = _runs(1, 2, 3, 100, 101, 400, 401, 402, 900)  # when somebody asks
    found = _figures(telemetry_day.habits({"backup": daily, "mailgate": asked, "new": daily[:5]}, {}, NOW))
    assert found["platform_job_usual_gap_seconds", "backup"] == 86400
    assert found["platform_job_last_ok_timestamp_seconds", "backup"] == NOW.timestamp()
    assert not {task for _, task in found} & {"mailgate", "new"}


def test_a_stopped_job_keeps_its_last_good_run_and_weekly_work_is_watched_by_its_journal_entry():
    stopped = _runs(*range(72, 72 + 24 * 9, 24))
    weekly = [NOW - timedelta(weeks=w) for w in range(9)]
    found = _figures(telemetry_day.habits({"backup": stopped}, {"news-digest": weekly[:8], "often": weekly}, NOW))
    assert NOW.timestamp() - found["platform_job_last_ok_timestamp_seconds", "backup"] == 72 * 3600
    assert found["platform_job_usual_gap_seconds", "often"] == 7 * 86400
    assert ("platform_job_usual_gap_seconds", "news-digest") not in found  # eight runs are seven gaps: not yet


def test_yesterdays_longest_run_is_set_beside_what_is_usual():
    # 03:05 on the 26th: yesterday is the 25th. Earlier days took 10 seconds, yesterday 45 at most.
    earlier = _runs(*(27 + 24 * d for d in range(1, 7)))
    found = _figures(telemetry_day.habits({"backup": [*earlier, *_runs(20, seconds=45.0), *_runs(10, seconds=12.0)],
                                           "young": _runs(10, 34, 58)}, {}, NOW))
    assert found["platform_job_day_longest_seconds", "backup"] == 45.0
    assert found["platform_job_usual_longest_seconds", "backup"] == 10.0
    assert ("platform_job_day_longest_seconds", "young") not in found


def test_only_good_runs_on_the_mac_in_the_last_sixty_days_count(log):
    ran(log)
    ran(log, exit_code=1)
    ran(log, day="2026-10-01")
    runs.append(runs.line("appliance-envoy", "container", NOW - timedelta(hours=1), 5, 1, runs.MB, None), log)
    with log.open("a") as f:
        f.write('{"at": "2026-12-25T04:00\n')
    with log.open() as lines:
        assert telemetry_day.worked(lines, NOW) == {"backup": [(datetime(2026, 12, 25, 3, 30, tzinfo=UTC), 10.0)]}
