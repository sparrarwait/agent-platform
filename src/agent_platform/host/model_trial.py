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
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform.models import catalogue

LABEL = "dev.agent-platform.vllm"
PLIST = Path("/Library/LaunchDaemons") / f"{LABEL}.plist"
PORT = 8001  # not in the gateway's settings, so no agent can be sent here
ALERTS = "http://127.0.0.1:9093/api/v2"
UK = ZoneInfo("Europe/London")
# Weekdays, clear of the nightly tests, the weekly digest and hunt, and the scouts on the 1st and 2nd.
FIRST_HOUR, LAST_HOUR = 10, 19
LONGEST = timedelta(hours=3)
START_WAIT, BACK_WAIT = 600, 600  # seconds
SPARE_GB = 20


class TrialError(Exception):
    """Fixed words for the person running it."""


def quiet(now: datetime) -> bool:
    local = now.astimezone(UK)
    return local.weekday() < 5 and FIRST_HOUR <= local.hour < LAST_HOUR and local.day > 2


def pick(path: Path, model_id: str) -> dict[str, Any]:
    """The model to try. One that isn't a candidate hasn't been agreed."""
    held = {m["id"]: m for m in catalogue.load(path).models if m["runs"] == "mac"}
    if model_id not in held:
        raise TrialError(f"no such local model as {model_id} in the registry. There are: {', '.join(held)}")
    if held[model_id]["status"] not in ("candidate", "in use"):
        raise TrialError(f"{model_id} is '{held[model_id]['status']}', not a candidate, so it isn't agreed for a trial")
    return held[model_id]


def candidate_command(plist: dict[str, Any], weights: str) -> list[str]:
    """The usual model's own command with another model and port, so that everything else is equal."""
    command = list(plist["ProgramArguments"])
    if command[1] != "serve" or "--port" not in command or command[command.index("--host") + 1] != "127.0.0.1":
        raise TrialError("the usual model's launchd job isn't in the form this script knows")
    command[2], command[command.index("--port") + 1] = weights, str(PORT)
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


def hold_alert(now: datetime) -> str | None:
    """Tell Alertmanager that the model is meant to be down. It ends by itself, so a crash can't leave it."""
    body = {"matchers": [{"name": n, "value": v, "isRegex": False, "isEqual": True}
                         for n, v in (("alertname", "ScrapeTargetDown"), ("job", "vllm"))],
            "startsAt": now.isoformat(), "endsAt": (now + LONGEST).isoformat(), "createdBy": "model-trial",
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


@dataclass
class Mac:
    """Everything that touches the Mac, in one place, so that the order of events can be tested without one."""

    user: str
    env: dict[str, str]
    home: str
    say: Callable[[str], None]

    def _as_user(self) -> dict[str, Any]:
        import pwd  # noqa: PLC0415

        return {"user": self.user, "group": pwd.getpwnam(self.user).pw_gid, "extra_groups": [], "cwd": self.home, "env": self.env}

    def run(self, command: list[str]) -> int:
        return subprocess.run(command, check=False, **self._as_user()).returncode  # noqa: S603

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
        return hold_alert(datetime.now(UTC))

    def release_alert(self, held: str) -> None:
        _alertmanager("DELETE", f"/silence/{held}")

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


def trial(mac: Mac, usual: str, command: list[str], tests: list[list[str]], log: Path) -> tuple[int, bool]:
    """How many tests ran, and whether the usual model is back. It is put back whatever happens in between."""
    held, process, ran = mac.hold_alert(), None, 0
    if held is None:
        mac.say("Alertmanager didn't take the note, so expect one alert that the model is down.")
    try:
        mac.say("Stopping the usual model. The agents have no local model from now.")
        mac.unload()
        if not _wait(mac, lambda: not mac.loaded() and mac.served(8000) is None, 180):
            raise TrialError("the usual model didn't stop")
        process = mac.start(command, log)
        mac.say(f"Starting {command[2]} where the agents can't reach it.")
        if not _wait(mac, lambda: process.poll() is not None or mac.served(PORT) == command[2], START_WAIT) \
                or process.poll() is not None:
            raise TrialError(f"{command[2]} didn't start. The reason is at the end of {log}")
        for test in tests:
            ran += mac.run(test) == 0
    finally:
        # From here a second Ctrl-C must not get in the way.
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        if process is not None:
            mac.stop(process)
        mac.say("Putting the usual model back.")
        back = put_back(mac, usual)
        if held:
            mac.release_alert(held)
        mac.say("PASS  the usual model is back and answering." if back else
                f"FAILED  the usual model isn't answering yet. Run: sudo launchctl bootstrap system {PLIST}")
    return ran, back


def tests_for(python: str, model_id: str, port: int, args: argparse.Namespace, *, general_only: bool) -> list[list[str]]:
    start, base = [python, "-E", "-s", "-m"], f"http://127.0.0.1:{port}"
    found = [[*start, "agent_platform.models.compare", "run", "--label", model_id, "--base-url", f"{base}/v1", "--journal", str(args.journal)]]
    if not general_only:  # the usual model sits these two every night
        found += [[*start, f"agent_platform.evals.{name}", "--cases", str(args.cases / f"{name}-eval.yaml"), "--config", str(args.config),
                   "--prompts", str(args.prompts), "--base-url", base, "--journal", str(args.journal)] for name in ("ops", "readers")]
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.model_trial", description=__doc__.splitlines()[0])
    parser.add_argument("model")
    for name in ("models", "config", "prompts", "cases", "journal"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args(argv)

    def say(line: str) -> None:
        print(line, flush=True)

    def stop(*_: object) -> None:
        raise KeyboardInterrupt

    try:
        chosen = pick(args.models, args.model)
        plist = plistlib.loads(PLIST.read_bytes())
        usual = plist["ProgramArguments"][2]
        env = {**plist["EnvironmentVariables"], "PATH": "/opt/homebrew/bin:/usr/bin:/bin"}
        mac = Mac(plist["UserName"], env, plist["WorkingDirectory"], say)
        if mac.served(8000) != usual:
            raise TrialError("the usual model isn't answering, so this isn't the time")
        if chosen["weights"] == usual:
            say(f"{chosen['name']} is the model in use. Running the three general tests on it, in place.")
            done = [mac.run(t) for t in tests_for(sys.executable, args.model, 8000, args, general_only=True)]
            say("PASS  scored" if not any(done) else "FAILED  not scored")
            return int(any(done))
        if chosen["status"] != "candidate":
            raise TrialError("the registry and the Mac disagree about which model is in use")
        if not quiet(datetime.now(UTC)):
            raise TrialError(f"trials run on weekdays from {FIRST_HOUR}:00 to {LAST_HOUR}:00, and not on the 1st or 2nd of a month")
        if shutil.disk_usage(plist["WorkingDirectory"]).free / 1e9 < chosen["size_gb"] + SPARE_GB:
            raise TrialError(f"the disk needs {chosen['size_gb'] + SPARE_GB:.0f} GB free")
        command = candidate_command(plist, chosen["weights"])
        say(f"Downloading {chosen['name']}, {chosen['size_gb']} GB. The usual model works on.")
        if mac.run([server_python(Path(command[0])), "-c", "import sys, huggingface_hub; huggingface_hub.snapshot_download(sys.argv[1])",
                    chosen["weights"]]):
            raise TrialError("the download didn't finish. Nothing was changed")
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, stop)
        tests = tests_for(sys.executable, args.model, PORT, args, general_only=False)
        ran, back = trial(mac, usual, command, tests, Path("/var/log/agent-platform/model-trial.log"))
        say(f"{ran} of {len(tests)} sets of tests were scored. The Models page shows them from tomorrow morning.")
        return 0 if back and ran == len(tests) else 1
    except KeyboardInterrupt:
        say("Stopped.")
    except (TrialError, catalogue.CatalogueError, OSError, KeyError, IndexError, ValueError) as exc:
        say(f"STOPPED  {exc}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
