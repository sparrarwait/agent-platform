"""Try another local model without the agents ever meeting it (decision B219).

    sudo python -m agent_platform.host.model_trial <id in config/models.yaml> --models M --config D \\
        --prompts P --cases C --journal J

The Mac has memory for one model at a time (B53). So, for one candidate that Chris has agreed to:

1. Download it while the usual model works on.
2. Stop the usual model, and start the candidate on another port, where the gateway doesn't look. The
   agents find no local model meanwhile, as in any outage: what they had to do waits or goes to Claude.
3. Run every test on it. The results go to the journal under the candidate's own name (B216).
4. Put the usual model back, whatever happened, and check that it answers.

For the model in use it only runs the three general tests on it where it is, so the scores compare.

Instead of one id, a round runs several in turn, with the usual model back between them:
    first   every test on the model in use, then on each candidate, set up as the model in use is
    second  the ops days with thinking on, for each of those, then the model in use with less memory set aside
    retest  questions about the nine domain files, shown in three sizes, on the model in use and one other
            (B280, B376). It keeps every reply, so running it again carries on, and a model already scored isn't run twice
    baseline every test on the model in use and each candidate, then the harness on the best (B426, model_baseline.py)
A run with other settings is scored under the model's name with the setting after it.
Nothing here changes which model the agents use: that is a reviewed change to the playbook's settings.
It needs root to stop and start the usual model's launchd job. The candidate and the tests run as the
platform user. A restart of the Mac also brings the usual model back.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform.agents.news import jobs as news
from agent_platform.agents.ops import jobs as ops_jobs
from agent_platform.host import job_state, runs
from agent_platform.journal import Journal, JournalError
from agent_platform.models import catalogue

LABEL = "dev.agent-platform.vllm"
PLIST = Path("/Library/LaunchDaemons") / f"{LABEL}.plist"
PORT = 8001  # not in the gateway's settings, so no agent can be sent here
ALERTS = "http://127.0.0.1:9093/api/v2"
UK = ZoneInfo("Europe/London")
# A trial takes the usual model away, so it starts only when nothing that needs the model is due soon
# (B219). The times of the Mac's own jobs are read from their installed launchd files, so a moved job
# moves the trial's hours with it. The number is the hours each may keep the model.
MODEL_JOBS = {"eval-ops": 1, "eval-readers": 1, "crazy-dave": 2, "architecture-scout": 2, "model-scout": 3}
# Timed jobs that never ask a model. Every timed job is in one list or the other, and a test sees to it.
OTHER_JOBS = frozenset({"attest", "backup", "chaos", "image-pins", "infrastructure", "investment-check", "loops", "patching",
                        "reporting-export", "reporting-facts", "secrets", "telemetry-day"})
NEEDED = timedelta(hours=2)  # the longest one model's tests have been allowed for
LONGEST = timedelta(hours=3)
# How much longer the alert stays quiet once the model is back. Prometheus has to scrape it again first,
# and in a round the next model may stop it within seconds.
SETTLE = timedelta(minutes=10)
ACTOR, NOTE = "spiffe://platform/system/model-trial", "model.trial"  # in the journal, where `ops` reads it
START_WAIT, BACK_WAIT = 600, 600  # seconds
SPARE_GB = 20
TEXT_ONLY = "prism-ml/Ternary-Bonsai-"  # these can also see, which costs about 1 GB that our work has no use for
# Where the deployed code is. The tests are started with `-m`, which finds it only from here: every
# launchd job that runs one has this as its working directory.
CODE = Path(__file__).resolve().parents[2]
ROUNDS, BASELINE = ("first", "second"), "baseline"
# The retest of 30 December 2026 (B376): the model in use and the one Gemma that passed the day before (B280).
RETEST, RETEST_MODELS = "retest", ("gemma-4-12b",)
RETEST_FOLDER = "retest-sizes"  # the first retest's answers stay in `retest`
NIGHTLY = ("eval-ops", "eval-readers")  # tests of the usual model: a retest runs through them, and they miss a night
RETEST_QUIET = timedelta(hours=8)  # the slowest model may take longer than the usual hold on the alert
TRIM_SHARE = "0.3"  # of the Mac's memory, against the usual 0.5 (B53)
SHARE_FLAG = "--gpu-memory-utilization"
# More memory for one model's tests, which Chris agreed on 1 January 2027. The server takes its share of the 26.8 GB that
# macOS lets the graphics chip have, so the usual 0.375 plans for about 10 GB, which this model's 8.9 GB of weights all but fill.
# 0.45 plans for about 12 GB, and the whole server may hold about 14. The model in use keeps its own limit (B419).
TRIAL_SHARES = {"prism-ml/Ternary-Bonsai-2.5-27B-mlx-2bit": "0.45"}
SCORED = ("PASS  scored ", " passed, p50 ", "wrong  ", "RETEST  ", " every round; model alone ")  # the lines where a test gives its result
WEIGHTS = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+")  # a repository's name, never an option to the server


class TrialError(Exception):
    """Fixed words for the person running it."""


class NotStarted(TrialError):
    """The model server gave up on this model, or took too long over it."""


@dataclass(frozen=True)
class Slot:
    """A time at which something needs the usual model, in launchd's own words."""

    name: str
    when: dict[str, int]  # Hour and Minute, and Day or Weekday (0 and 7 are Sunday) if not daily
    hours: int


def schedule(daemons: Path, news_config: Path) -> list[Slot]:
    slots = []
    for name, hours in MODEL_JOBS.items():
        path = daemons / f"dev.agent-platform.{name}.plist"
        if not path.exists():
            continue  # not installed, so it won't run
        times = plistlib.loads(path.read_bytes()).get("StartCalendarInterval")
        times = [times] if isinstance(times, dict) else times
        if not times:
            raise TrialError(f"can't tell when {name} runs, so it isn't safe to take the model away")
        slots += [Slot(name, when, hours) for when in times]
    if not slots:
        raise TrialError("found none of the Mac's timed jobs, so can't tell when it is safe")
    # Two agents keep their own time, inside their containers.
    weekly = news.load_config(news_config)
    return [*slots, Slot("the ops digest", {"Hour": ops_jobs.DIGEST_HOUR, "Minute": 0}, 1),
            Slot("the news digest", {"Weekday": (news.DAYS.index(weekly.run_day) + 1) % 7, "Hour": weekly.run_hour_uk, "Minute": 0}, 2)]


def clash(slots: list[Slot], now: datetime, needed: timedelta = NEEDED, *,
          running: Callable[[str], bool] = lambda name: False,
          over: Callable[[str, datetime], bool] = lambda name, since: False) -> str | None:
    """The job that a trial started now would run into, or that may still be running.

    `running` and `over` ask the Mac about its own timed jobs. One that has finished since it was due no longer
    holds the model, however long it was allowed. One that is running does, even past that time. The two digests
    run inside containers, which can't be asked, so they keep their allowed hours."""
    for name in dict.fromkeys(s.name for s in slots if s.name in MODEL_JOBS):
        if running(name):
            return f"{name} is running, so start once it has finished"
    local = now.astimezone(UK)
    found = []
    for days in (-1, 0, 1):
        day = local + timedelta(days=days)
        for slot in slots:
            when = slot.when
            if when.get("Day", day.day) != day.day or when.get("Month", day.month) != day.month \
                    or when.get("Weekday", day.isoweekday()) % 7 != day.isoweekday() % 7:
                continue
            start = day.replace(hour=when.get("Hour", 0), minute=when.get("Minute", 0), second=0, microsecond=0)
            if start < local + needed and start + timedelta(hours=slot.hours) > local:
                if start <= local and slot.name in MODEL_JOBS and over(slot.name, start):
                    continue
                found.append((start, slot))
    if not found:
        return None
    start, slot = min(found, key=lambda f: f[0])
    free = max(s + timedelta(hours=x.hours) for s, x in found)
    return f"{slot.name} is due {start:%A at %H:%M}, so start after {free:%H:%M}"


def pick(path: Path, model_id: str) -> dict[str, Any]:
    """The model to try. One that isn't a candidate hasn't been agreed."""
    held = {m["id"]: m for m in catalogue.load(path).models if m["runs"] == "mac"}
    if model_id not in held:
        raise TrialError(f"no such local model as {model_id} in the registry. There are: {', '.join(held)}")
    if held[model_id]["status"] not in ("candidate", "in use"):
        raise TrialError(f"{model_id} is '{held[model_id]['status']}', not a candidate, so it isn't agreed for a trial")
    return held[model_id]


@dataclass(frozen=True)
class Variant:
    """One model with one set of settings."""

    model: str  # its id in the registry
    weights: str
    size_gb: float
    think: bool = False  # only the ops days are run with it on
    share: str = ""  # of memory, where it differs from the usual

    @property
    def label(self) -> str:
        return self.model + (".think" if self.think else "") + (f".share-{self.share}" if self.share else "")

    @property
    def tag(self) -> str:
        return "thinking" if self.think else f"memory share {self.share}" if self.share else ""


def plan(path: Path, name: str, usual: str) -> list[Variant]:
    """What to run for one id, or for a round."""
    if name == RETEST:
        in_use = [m for m in catalogue.load(path).models if m["runs"] == "mac" and m["weights"] == usual]
        if not in_use:
            raise TrialError("the model in use isn't in the registry")
        chosen = [in_use[0], *(pick(path, m) for m in RETEST_MODELS)]
        return _named([Variant(m["id"], m["weights"], m["size_gb"]) for m in chosen])
    if name not in (*ROUNDS, BASELINE):
        chosen = pick(path, name)
        if chosen["weights"] != usual and chosen["status"] != "candidate":
            raise TrialError("the registry and the Mac disagree about which model is in use")
        return _named([Variant(chosen["id"], chosen["weights"], chosen["size_gb"])])
    mac = [m for m in catalogue.load(path).models if m["runs"] == "mac"]
    base = [m for m in mac if m["weights"] == usual]
    if not base:
        raise TrialError("the model in use isn't in the registry")
    models = base + [m for m in mac if m["status"] == "candidate" and m["weights"] != usual]
    if name in ("first", BASELINE):
        return _named([Variant(m["id"], m["weights"], m["size_gb"]) for m in models])
    return _named([*(Variant(m["id"], m["weights"], m["size_gb"], think=True) for m in models),
                   Variant(base[0]["id"], usual, base[0]["size_gb"], share=TRIM_SHARE)])


def _named(variants: list[Variant]) -> list[Variant]:
    for variant in variants:
        if not WEIGHTS.fullmatch(variant.weights):
            raise TrialError(f"the registry's name for {variant.model}'s weights isn't a repository's name")
    return variants


def candidate_command(plist: dict[str, Any], weights: str, share: str = "") -> list[str]:
    """The usual model's own command with another model and port, so that everything else is equal."""
    command = list(plist["ProgramArguments"])
    if command[1] != "serve" or "--port" not in command or command[command.index("--host") + 1] != "127.0.0.1":
        raise TrialError("the usual model's launchd job isn't in the form this script knows")
    command[2], command[command.index("--port") + 1] = weights, str(PORT)
    if share := share or TRIAL_SHARES.get(weights, ""):
        if SHARE_FLAG not in command:
            raise TrialError("the usual model's launchd job sets no memory share to change")
        command[command.index(SHARE_FLAG) + 1] = share
    if weights.startswith(TEXT_ONLY):
        command.append("--language-model-only")
    return command


def server_python(server: Path) -> str:
    """The Python that the model server runs on, which has Hugging Face's own downloader."""
    text = server.read_text(errors="replace")[:4000]
    if found := re.match(r"#!\s*(/\S*python[\d.]*)\s*$", text.split("\n", 1)[0]):
        return found[1]
    # Homebrew sometimes puts a small shell script in front of the real one.
    for path in re.findall(r"/[^\s\"']+/bin/vllm\b", text):
        python = Path(path).parent / "python"
        if Path(path) != server and python.exists():
            return str(python)
    raise TrialError("can't find the model server's own Python to download with. Nothing was changed")


def served(port: int, timeout: float = 5) -> str | None:
    """The weights behind a port, or None if nothing answers."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/v1/models", timeout=timeout) as reply:
            return str(json.load(reply)["data"][0]["root"])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def hold_alert(now: datetime, until: datetime | None = None, held: str | None = None) -> str | None:
    """Tell Alertmanager that the model is meant to be down. It ends by itself, so a crash can't leave it.
    With `held`, the note already there is given a new end."""
    body = {**({"id": held} if held else {}),"matchers": [{"name": n, "value": v, "isRegex": False, "isEqual": True}
                         for n, v in (("alertname", "ScrapeTargetDown"), ("job", "vllm"))],
            "startsAt": now.isoformat(), "endsAt": (until or now + LONGEST).isoformat(), "createdBy": "model-trial",
            "comment": "A model trial is running (B219)"}
    return _alertmanager("POST", "/silences", body)


def _alertmanager(method: str, path: str, body: dict[str, Any] | None = None) -> str | None:
    request = urllib.request.Request(ALERTS + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as reply:
            text = reply.read()
        return str(json.loads(text)["silenceID"]) if text.strip() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def footprint_gb(group: int) -> float | None:
    """What a model server and its workers hold, GPU memory included, as `top` counts it."""
    def rows(command: list[str]) -> list[list[str]]:
        out = subprocess.run(command, check=False, capture_output=True, text=True, timeout=60).stdout  # noqa: S603
        return [line.split() for line in out.splitlines()]

    try:
        pids = {w[0] for w in rows(["/bin/ps", "-A", "-o", "pid=,pgid="]) if len(w) == 2 and w[1] == str(group)}
        return total_gb(rows(["/usr/bin/top", "-l", "1", "-stats", "pid,mem"]), pids)
    except (OSError, subprocess.SubprocessError):
        return None


def total_gb(rows: list[list[str]], pids: set[str]) -> float | None:
    units = {"K": 1e-6, "M": 1e-3, "G": 1.0}
    found = [float(m[1]) * units[m[2]] for w in rows if len(w) >= 2 and w[0] in pids
             if (m := re.match(r"([\d.]+)([KMG])", w[1]))]
    return round(sum(found), 1) if found else None


@dataclass
class Mac:
    """Everything that touches the Mac, in one place, so that the order of events can be tested without one."""

    user: str
    env: dict[str, str]
    home: str
    say: Callable[[str], None]
    scored: list[str] = field(default_factory=list)  # each test's own last word, for the summary
    held_gb: float | None = None
    journal: Path | None = None
    quiet: timedelta = LONGEST  # how long the alert about a missing model may be held back

    def _as_user(self) -> dict[str, Any]:
        import pwd  # noqa: PLC0415

        # The logs' folder is open to one group only, which launchd gives the nightly tests. Without it a run can't
        # add its line to the log of what each job used (B250).
        logs = [runs.LOG.parent.stat().st_gid] if runs.LOG.parent.exists() else []
        return {"user": self.user, "group": pwd.getpwnam(self.user).pw_gid, "extra_groups": logs, "cwd": self.home, "env": self.env}

    def run(self, command: list[str]) -> int:
        said, last = len(self.scored), ""
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **{**self._as_user(), "cwd": CODE}) as process:  # noqa: S603
            try:
                for raw in process.stdout or ():
                    line = raw.decode(errors="replace").rstrip("\n")
                    self.say(line)
                    last = line.strip() or last
                    if any(words in line for words in SCORED):
                        self.scored.append(line.strip().split("; journal event")[0])
            except BaseException:
                process.kill()  # or a stop would wait for the test to finish
                raise
        if process.returncode and len(self.scored) == said:  # or the summary would say nothing at all
            self.scored.append(f"not scored: {last}")
        return process.returncode

    def measure(self, pid: int) -> None:
        self.held_gb = footprint_gb(pid)  # it leads its own group

    def usual_pid(self) -> int | None:
        out = subprocess.run(["/bin/launchctl", "print", f"system/{LABEL}"], check=False, capture_output=True, text=True).stdout  # noqa: S603
        found = re.search(r"^\s*pid = (\d+)$", out, re.MULTILINE)
        return int(found[1]) if found else None

    def start(self, command: list[str], log: Path) -> subprocess.Popen[bytes]:
        with log.open("ab") as out:
            # A session of its own, so that it and anything it starts can be stopped together.
            return subprocess.Popen(command, stdout=out, stderr=out, start_new_session=True, **self._as_user())  # noqa: S603

    def stop(self, process: subprocess.Popen[bytes]) -> None:
        for sig, wait in ((signal.SIGTERM, 60), (signal.SIGKILL, 30)):
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                pass
            try:
                process.wait(wait)
                return
            except subprocess.TimeoutExpired:
                continue

    def _launchctl(self, *words: str) -> int:
        return subprocess.run(["/bin/launchctl", *words], check=False, capture_output=True).returncode  # noqa: S603

    def loaded(self) -> bool:
        return self._launchctl("print", f"system/{LABEL}") == 0

    def unload(self) -> None:
        self._launchctl("bootout", f"system/{LABEL}")

    def load(self) -> None:
        self._launchctl("bootstrap", "system", str(PLIST))

    def served(self, port: int) -> str | None:
        return served(port)

    def hold_alert(self) -> str | None:
        now = datetime.now(UTC)
        return hold_alert(now, now + self.quiet)

    def release_alert(self, held: str, *, back: bool) -> None:
        now = datetime.now(UTC)
        # A model that didn't come back should be heard about at once.
        if not back or hold_alert(now, now + SETTLE, held) is None:
            _alertmanager("DELETE", f"/silence/{held}")

    def note(self, what: dict[str, Any]) -> None:
        """So that `ops` knows a stopped model was stopped on purpose. A trial goes on without it."""
        if self.journal is None:
            return
        try:
            with Journal(self.journal) as journal:
                journal.append(ACTOR, NOTE, what)
        except (JournalError, OSError, sqlite3.Error) as exc:
            self.say(f"The journal didn't take the note that a trial is running: {exc}")

    def running(self, name: str) -> bool:
        out = subprocess.run(["/bin/launchctl", "print", f"system/{job_state.PREFIX}{name}"], check=False, capture_output=True, text=True).stdout  # noqa: S603
        return job_state.is_running(out)

    def over(self, name: str, since: datetime) -> bool:
        return job_state.finished_since(name, since)

    def clash(self, slots: list[Slot], needed: timedelta = NEEDED) -> str | None:
        return clash(slots, datetime.now(UTC), needed, running=self.running, over=self.over)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _wait(mac: Mac, ready: Callable[[], bool], seconds: int, step: int = 5) -> bool:
    for _ in range(seconds // step):
        if ready():
            return True
        mac.sleep(step)
    return ready()


def put_back(mac: Mac, weights: str) -> bool:
    """Load the usual model and see it answer. launchd refuses while the old job is still stopping, so ask again."""
    def ready() -> bool:
        if not mac.loaded():
            mac.load()
        return mac.served(8000) == weights
    return _wait(mac, ready, BACK_WAIT)


def why(log: Path, start: int) -> str:
    """The last error a server wrote from there on, cut short. Its log is written by the server, so it is only shown.
    The server ends with one that only points back to the real one, so that is skipped."""
    try:
        with log.open("rb") as held:
            held.seek(start)
            lines = held.read()[-200_000:].decode(errors="replace").splitlines()
    except OSError:
        return ""
    errors = [line[m.start():].strip() for line in lines if (m := re.search(r"\b\w*(Error|Exception)\b: ", line))]
    real = [e for e in errors if "See root cause above" not in e] or errors
    return "".join(c for c in real[-1] if c.isprintable())[:400] if real else ""


def trial(mac: Mac, usual: str, command: list[str], tests: list[list[str]], log: Path) -> tuple[int, bool]:
    """How many tests ran, and whether the usual model is back. It is put back whatever happens in between."""
    held, process, ran = mac.hold_alert(), None, 0
    if held is None:
        mac.say("Alertmanager didn't take the note, so expect one alert that the model is down.")
    try:
        mac.say("Stopping the usual model. The agents have no local model from now.")
        mac.note({"state": "started", "weights": command[2]})
        mac.unload()
        if not _wait(mac, lambda: not mac.loaded() and mac.served(8000) is None, 180):
            raise TrialError("the usual model didn't stop")
        written = log.stat().st_size if log.exists() else 0
        process = mac.start(command, log)
        mac.say(f"Starting {command[2]} where the agents can't reach it.")
        if not _wait(mac, lambda: process.poll() is not None or mac.served(PORT) == command[2], START_WAIT) \
                or process.poll() is not None:
            raise NotStarted(f"{command[2]} didn't start. {why(log, written) or 'It gave no reason'} (more in {log})")
        for test in tests:
            ran += mac.run(test) == 0
        mac.measure(process.pid)
    finally:
        # From here a second Ctrl-C must not get in the way.
        before = {sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        if process is not None:
            mac.stop(process)
        mac.say("Putting the usual model back.")
        back = put_back(mac, usual)
        if held:
            mac.release_alert(held, back=back)
        mac.note({"state": "finished", "usual_model_back": back})
        mac.say("PASS  the usual model is back and answering." if back else
                f"FAILED  the usual model isn't answering yet. Run: sudo launchctl bootstrap system {PLIST}")
        for sig, handler in before.items():  # a round goes on to the next model, and must stay stoppable
            signal.signal(sig, handler)
    return ran, back


def tests_for(python: str, variant: Variant, port: int, args: argparse.Namespace, *, general_only: bool = False,
              retest: Path | None = None, plain_ops: bool = False) -> list[list[str]]:
    start, base = [python, "-E", "-s", "-m"], f"http://127.0.0.1:{port}"
    if retest:
        return [[*start, "agent_platform.evals.platform_questions", "--config", str(args.config), "--prompts", str(args.prompts),
                 "--base-url", base, "--out", str(retest / variant.label)]]
    tag = ["--tag", variant.tag] if variant.tag else []

    def evals(name: str, *extra: str) -> list[str]:
        return [*start, f"agent_platform.evals.{name}", "--cases", str(args.cases / f"{name}-eval.yaml"), "--config", str(args.config),
                "--prompts", str(args.prompts), "--base-url", base, "--journal", str(args.journal), *extra, *tag]

    if plain_ops:  # the ops days with no reasoning first, for a model that reasons past the room it is given (B426)
        return [evals("ops", "--plain")]
    if variant.think:  # reasoning is what is in question, and the ops days are where it shows. All tests would take hours
        return [evals("ops", "--think")]
    general = [*start, "agent_platform.models.compare", "run", "--label", variant.label, "--base-url", f"{base}/v1",
               "--journal", str(args.journal), *tag]
    return [general] if general_only else [general, evals("ops"), evals("readers")]


def summary(label: str, scored: list[str], held_gb: float | None, seconds: float) -> list[str]:
    memory = f"{held_gb} GB" if held_gb is not None else "not measured"
    return [f"{label}: {seconds / 60:.0f} min, memory held {memory}", *(f"    {line}" for line in scored)]


def run_variant(mac: Mac, variant: Variant, plist: dict[str, Any], args: argparse.Namespace,
                *, everything: bool, retest: Path | None = None) -> tuple[bool, bool, list[str]]:
    """Whether every test was scored, whether the usual model is answering, and what to say at the end."""
    usual = plist["ProgramArguments"][2]
    mac.scored, mac.held_gb, began = [], None, time.monotonic()
    if variant.weights == usual and not variant.share:
        mac.say(f"Testing {variant.label}, the model in use, where it is.")
        tests = tests_for(sys.executable, variant, 8000, args, general_only=not everything, retest=retest)
        ran = sum(mac.run(t) == 0 for t in tests)
        back = mac.served(8000) == usual
        if pid := mac.usual_pid():
            mac.measure(pid)
    else:
        tests = tests_for(sys.executable, variant, PORT, args, retest=retest)
        command = candidate_command(plist, variant.weights, variant.share)
        ran, back = trial(mac, usual, command, tests, Path("/var/log/agent-platform/model-trial.log"))
    return ran == len(tests), back, summary(variant.label, mac.scored, mac.held_gb, time.monotonic() - began)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.model_trial", description=__doc__.splitlines()[0])
    parser.add_argument("model", help="an id in the registry, a round (first or second), retest, or baseline")
    for name in ("models", "config", "prompts", "cases", "journal"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--harness", type=Path, help="the folder with everything the harness reads, for a baseline")
    args = parser.parse_args(argv)
    if args.model == BASELINE and not args.harness:
        parser.error("a baseline needs --harness")

    def say(line: str) -> None:
        print(line, flush=True)

    def stop(*_: object) -> None:
        raise KeyboardInterrupt

    told: list[str] = []
    try:
        plist = plistlib.loads(PLIST.read_bytes())
        usual = plist["ProgramArguments"][2]
        env = {**plist["EnvironmentVariables"], "PATH": "/opt/homebrew/bin:/usr/bin:/bin"}
        mac = Mac(plist["UserName"], env, plist["WorkingDirectory"], say, journal=args.journal)
        variants = plan(args.models, args.model, usual)
        if mac.served(8000) != usual:
            raise TrialError("the usual model isn't answering, so this isn't the time")
        others = [v for v in variants if v.weights != usual or v.share]  # these take the usual model's place
        slots = schedule(PLIST.parent, args.config / "news.yaml") if others else []
        out = Path(plist["WorkingDirectory"]) / RETEST_FOLDER if args.model == RETEST else None
        if out:
            slots, mac.quiet = [s for s in slots if s.name not in NIGHTLY], RETEST_QUIET
        if args.model != BASELINE and (due := mac.clash(slots)):  # a baseline waits instead
            raise TrialError(f"not now: {due}")
        if wanted := {v.weights: v.size_gb for v in variants if v.weights != usual}:
            if shutil.disk_usage(plist["WorkingDirectory"]).free / 1e9 < sum(wanted.values()) + SPARE_GB:
                raise TrialError(f"the disk needs {sum(wanted.values()) + SPARE_GB:.0f} GB free")
            python = server_python(Path(plist["ProgramArguments"][0]))
            for weights, size in wanted.items():
                say(f"Downloading {weights}, {size} GB, if it isn't here already. The usual model works on.")
                if mac.run([python, "-c", "import sys, huggingface_hub; huggingface_hub.snapshot_download(sys.argv[1])", weights]):
                    if not out and args.model != BASELINE:
                        raise TrialError("the download didn't finish. Nothing was changed")
                    told += [f"{v.label}: not scored, its download didn't finish" for v in variants if v.weights == weights]
                    variants = [v for v in variants if v.weights != weights]
                    mac.scored = []
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, stop)
        good = not told
        if args.model == BASELINE:
            from agent_platform.host import model_baseline  # it uses this module

            whole, lines = model_baseline.main_part(sys.modules[__name__], mac, variants, plist, args, slots, missing=list(told))
            told, good, variants = [*told, *lines], whole, []
        for n, variant in enumerate(variants):
            done = out / variant.label / "result.txt" if out else None
            if done and done.exists():
                mac.scored = []
                mac.run(["/bin/cat", str(done)])  # as the platform user, who owns the folder: root reads nothing in it
                told += [f"{variant.label}: done in an earlier run", *(f"    {line}" for line in mac.scored)]
                continue
            if variant in others and (due := mac.clash(slots)):
                told.append(f"Not run, as {due}: {', '.join(v.label for v in variants[n:])}")
                good = False
                break
            try:
                scored, back, lines = run_variant(mac, variant, plist, args, everything=args.model in ROUNDS, retest=out)
            except TrialError as exc:  # one model that won't start doesn't stop the rest
                scored, back, lines = False, mac.served(8000) == usual, [f"{variant.label}: not scored, {exc}"]
            told += lines
            good = good and scored and back
            if not back:
                break
        say("\n--- Summary: paste from here into the thread. The Models page shows the scores from tomorrow.")
        say("\n".join(told))
        if out:
            say("\nThen run this and attach the file it makes, so Claude can mark the written answers:\n"
                f"    sudo -u {plist['UserName']} sh -c 'cd \"{out}\" && grep -r \"\" */to-mark.jsonl */sat.jsonl' > ~/Downloads/retest-sizes.txt")
        return int(not good)
    except KeyboardInterrupt:
        say("\n".join([*told, "Stopped."]))
    except (TrialError, catalogue.CatalogueError, OSError, KeyError, IndexError, ValueError) as exc:
        say(f"STOPPED  {exc}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
