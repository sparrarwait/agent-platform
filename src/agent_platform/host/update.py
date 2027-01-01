"""Install what has been merged, with one yes from Chris (decisions B220 to B222).

Run by scripts/update-mac.sh in Chris's admin account. In order:

1. Fetch main, list what is new since the last install, and look at its tests on GitHub.
2. Ask for the Mac password. That is the yes, and it covers exactly the commit in the list. If the
   tests are still running, wait for them before anything changes (B415).
   Then try that commit in a sandpit built from nothing: the gateway test and the chaos agent's
   attack. If either fails, stop before anything live is touched (B420).
3. Wait for a gap between the jobs that mustn't be interrupted. A job that says it only looks
   holds the install up only while it is running (B320).
4. Fill in this Mac's own settings, then kill switch on, security updates for Homebrew's software
   (B238), playbook, gateway test, `ops` check and the Mac's security check.
5. Kill switch off again, only if it was off before and nothing else has turned it on since. Then
   the chaos agent tries every lock.
6. Note on the roadmap the date each thing it delivered arrived (B254).

With `--then <trial>`, that one yes also starts `scripts/model-trial.sh <trial>` once everything has passed. The
password is handed to its one `sudo` and forgotten. Nothing is left cached for anything else to use.

Any failure stops there with the kill switch on. Standard library only: it runs before anything
is installed. It keeps running the version it started as, so a change to this file counts from the
next install.
"""

from __future__ import annotations

import argparse
import configparser
import fcntl
import getpass
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.host import job_state

REPO = "sparrarwait/agent-platform"
ROOT = Path(__file__).resolve().parents[3]
LIB = Path("/opt/agent-platform/lib")
INSTALLED = Path("/opt/agent-platform/installed-commit")
ATTEST = Path("/var/log/agent-platform/attest-latest.json")
DAEMONS = Path("/Library/LaunchDaemons")
PREFIX = job_state.PREFIX
SWITCH = "/Users/platform/appliance/state/killswitch/data.json"
SETTINGS = Path("mac/ansible/host_vars/localhost.yml")
BREW = "/opt/homebrew/bin/brew"
# The roadmap's items as the playbook installed them, and the date each built one arrived (B254).
PAGES = Path("/Users/platform/data/pages/runtime")
# What the nightly check (B235) found in Homebrew's software, with a newer version to install.
FLAWED = "http://127.0.0.1:9090/api/v1/query?query=platform_patching_due_timestamp_seconds%7Bpart%3D%22software%22%7D"
TESTS_WAIT_MINUTES = 45  # how long to wait for GitHub's checks before giving up (B415)
TESTS_POLL_SECONDS = 90  # GitHub allows 60 unsigned requests an hour
QUIET_MINUTES = 45  # no timed job may be due this soon, unless its plist carries LOOKS_ONLY
# In a job's plist: it only looks, so it may start in the middle of an install (B320).
LOOKS_ONLY = "AgentPlatformLooksOnly"

# The checks GitHub insists on before a merge (infra/github, B246).
REQUIRED = frozenset({
    "test", "opentofu (fmt, validate)", "gitleaks (full history)", "workflow lint (actionlint, zizmor)", "semgrep",
    "known flaws (packages, images)", "trivy (filesystem and misconfiguration)", "zap (our own web pages)",
    "analyse (python)", "analyse (actions)",
})

# What the locks are made of. A change to any of these is pointed out in the list.
LOCKS = (
    "config/agents.yaml", "config/identity/", "infra/", "mac/appliance/", "mac/identity/",
    "mac/ansible/roles/appliance/", "mac/ansible/roles/attestation/", "mac/ansible/roles/hardening/",
    "mac/ansible/roles/platform_user/", "mac/ansible/roles/platformd/", "mac/ansible/roles/secrets/",
    "scripts/gateway-test.sh", "scripts/ops-test.sh", "scripts/update-mac.sh",
    "src/agent_platform/appliance/", "src/agent_platform/host/attest.py",
    "src/agent_platform/host/update.py", "src/agent_platform/identity/",
    "src/agent_platform/platformd.py", "src/agent_platform/secrets/",
    "mac/sandpit/", "scripts/sandpit.sh", "src/agent_platform/sandpit/",
)
# Changes the playbook doesn't install, and what they need instead.
EXTRA = (
    (("infra/oci/reporting/", "apex/"),
     "the reporting database or app: needs your Oracle sign-in and the database password (scripts/reporting-db.sh)"),
    (("infra/github/", "infra/tailscale/", "infra/oci/"),
     "the cloud setup: needs its own OpenTofu plan and your yes to it"),
)

# The always-on jobs that run each Homebrew package. They are stopped before it is replaced, and the
# playbook starts whatever isn't running. Anything else picks up the new version when it next starts.
PYTHON_JOBS = ("platformd", "issuer", "browser-rule", "telemetry")
RUN_BY = {
    "colima": ("colima",), "lima": ("colima",), "node_exporter": ("node-exporter",), "vllm-metal": ("vllm",),
    "python@3.12": PYTHON_JOBS, "openssl@3": PYTHON_JOBS, "sqlite": PYTHON_JOBS,
}

OCID = r"ocid1\.{}\.[a-z0-9]+\.[a-z0-9-]*\.[a-zA-Z0-9._-]+"
SHAPES = {
    "report_host": re.compile(r"[a-zA-Z0-9-]+\.adb\.[a-z0-9-]+\.oraclecloudapps\.com"),
    "oci_user_ocid": re.compile(OCID.format("user")),
    "oci_tenancy_ocid": re.compile(OCID.format("tenancy")),
    "oci_vault_id": re.compile(OCID.format("vault")),
    "oci_compartment_id": re.compile(OCID.format("compartment")),
    "watchman_tailnet_ip": re.compile(r"100\.\d{1,3}\.\d{1,3}\.\d{1,3}"),
}


class Stop(Exception):
    """Something isn't right, in words Chris can act on."""


class NoAnswer(Stop):
    """GitHub couldn't be asked, which may be different next time."""


@dataclass
class Done:
    code: int
    out: str


@dataclass
class Shell:
    """Runs commands. Everything they print goes to the log, except where `quiet` says not to."""

    log: Path
    password: str = field(default="", repr=False)

    def run(self, argv: Sequence[str], *, stdin: str = "", cwd: Path = ROOT, quiet: bool = False,
            timeout: float | None = None) -> Done:
        try:
            made = subprocess.run(list(argv), input=stdin, cwd=cwd, stdout=subprocess.PIPE, timeout=timeout,
                                  stderr=subprocess.DEVNULL if quiet else subprocess.STDOUT, text=True,
                                  errors="replace", check=False)
            done = Done(made.returncode, made.stdout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            done = Done(127, f"{argv[0]}: {type(exc).__name__}")
        if not quiet:
            with self.log.open("a") as fh:
                fh.write(f"\n$ {' '.join(argv)}\n{done.out}\n(exit code {done.code})\n")
        return done

    def sudo_ready(self) -> bool:
        """Let sudo remember the password for this Terminal window, which lasts five minutes."""
        return self.run(["sudo", "-S", "-p", "", "-v"], stdin=self.password + "\n", quiet=True).code == 0

    def fetch(self, url: str) -> Any:
        # Only an https address on api.github.com, or this Mac's own Prometheus.
        request = urllib.request.Request(url, headers={"User-Agent": "mac-update", "Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as reply:  # noqa: S310 # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            return json.load(reply)


# --- 1. What is new -------------------------------------------------------------------------

def git(shell: Shell, *args: str) -> str:
    done = shell.run(["git", *args])
    if done.code:
        raise Stop(f"git {args[0]} failed: {done.out.strip()[-300:]}")
    return done.out.strip()


def is_ancestor(shell: Shell, older: str, newer: str) -> bool:
    return shell.run(["git", "merge-base", "--is-ancestor", older, newer]).code == 0


def find_target(shell: Shell) -> str:
    if git(shell, "rev-parse", "--abbrev-ref", "HEAD") != "main":
        raise Stop("this copy of the code isn't on its main branch")
    if git(shell, "status", "--porcelain", "--untracked-files=no"):
        raise Stop("files in this copy of the code have been changed by hand (`git status` names them)")
    git(shell, "fetch", "--quiet", "origin", "main")
    target = git(shell, "rev-parse", "origin/main")
    if not is_ancestor(shell, "HEAD", target):
        raise Stop("this copy of the code has changes that aren't on GitHub")
    return target


def check_tests(shell: Shell, target: str) -> tuple[bool, list[str]]:
    """Stop if a required check failed on this very commit.

    Returns whether any is still to finish, and the other checks that failed.
    """
    try:
        runs = shell.fetch(f"https://api.github.com/repos/{REPO}/commits/{target}/check-runs?per_page=100")["check_runs"]
        runs = [r for r in runs if r["app"]["slug"] == "github-actions"]
        waiting = {r["name"] for r in runs if r["status"] != "completed"}
        bad = {r["name"]: r["conclusion"] for r in runs if r["status"] == "completed"
               and r["conclusion"] not in ("success", "neutral", "skipped")}
        names = {r["name"] for r in runs}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise NoAnswer(f"GitHub didn't say whether the tests passed ({type(exc).__name__})") from None
    failed = sorted(n for n in REQUIRED & bad.keys() if bad[n] != "cancelled")
    if failed:
        raise Stop(f"these checks failed on GitHub: {', '.join(failed)}")
    if REQUIRED & bad.keys():
        raise Stop("GitHub cancelled these checks, usually because something newer was merged: "
                   f"{', '.join(sorted(REQUIRED & bad.keys()))}. Run the installer again to see the new list")
    return bool(REQUIRED & waiting or REQUIRED - names), sorted(bad)


def wait_for_tests(shell: Shell, say: Callable[[str], None], target: str,
                   sleep: Callable[[float], None]) -> list[str]:
    """Look again until the required checks have finished. Returns the others that failed."""
    say(f"Waiting up to {TESTS_WAIT_MINUTES} minutes for the tests. You can leave this running. "
        "Nothing has changed yet; Control-C stops here.")
    for _ in range(TESTS_WAIT_MINUTES * 60 // TESTS_POLL_SECONDS):
        sleep(TESTS_POLL_SECONDS)
        try:
            running, others = check_tests(shell, target)
        except NoAnswer:
            continue  # a dropped connection shouldn't end the wait
        if not running:
            return others
    raise Stop(f"the tests hadn't finished on GitHub after {TESTS_WAIT_MINUTES} minutes. Nothing has changed")


def passed(say: Callable[[str], None], others: list[str]) -> None:
    say("The tests passed on GitHub." + (f" These other checks failed: {', '.join(others)}." if others else ""))


def last_installed(shell: Shell, target: str) -> str | None:
    try:
        commit = INSTALLED.read_text().strip()
    except OSError:
        return None
    return commit if re.fullmatch(r"[0-9a-f]{40}", commit) and is_ancestor(shell, commit, target) else None


def describe(shell: Shell, since: str | None, target: str) -> str:
    if since is None:
        titles = git(shell, "log", "-10", "--format=  - %s", target)
        return ("There is no record of the last install, so this shows the ten newest changes and\n"
                f"can't say which are already on the Mac:\n\n{titles}")
    titles = git(shell, "log", "--format=  - %s", f"{since}..{target}")
    if not titles:
        return "Nothing new has been merged since the last install."
    lines = [f"New since the last install:\n\n{titles}"]
    # Without rename detection, a file moved out of a lock's folder still shows its old path.
    changed = git(shell, "diff", "--no-renames", "--name-only", since, target).splitlines()
    locks = sorted({lock for lock in LOCKS if any(path.startswith(lock) for path in changed)})
    if locks:
        lines.append("Changes the locks (gateway, kill switch, keys or this installer):\n\n"
                     + "\n".join(f"  - {lock}" for lock in locks))
    needs: list[str] = []
    for path in changed:
        needs += [what for starts, what in EXTRA if path.startswith(starts)][:1]
    if needs:
        lines.append("This installer won't do these. Ask Claude for the steps:\n\n"
                     + "\n".join(f"  - {what}" for what in dict.fromkeys(needs)))
    return "\n\n".join(lines)


def homebrew_fixes(shell: Shell, say: Callable[[str], None]) -> dict[str, str]:
    """Homebrew packages with a serious flaw and a newer version: full name -> "old -> new" (B238)."""
    try:
        flawed = {r["metric"]["program"] for r in shell.fetch(FLAWED)["data"]["result"]}
        if not flawed:
            return {}
        done = shell.run([BREW, "outdated", "--json=v2", "--formula"], quiet=True, timeout=300)
        return {f["name"]: f"{', '.join(f['installed_versions'])} -> {f['current_version']}"
                for f in json.loads(done.out)["formulae"]
                if f["name"].rpartition("/")[2] in flawed and not f.get("pinned")
                and re.fullmatch(r"[a-z0-9][a-z0-9@+._/-]*", f["name"])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        say("note     couldn't tell whether Homebrew's software needs a security update, so it is left as it is\n")
        return {}


def upgrade_homebrew(shell: Shell, say: Callable[[str], None], fixes: dict[str, str], sleep: Callable[[float], None]) -> None:
    """Install exactly the versions in the list. The playbook then starts what was stopped here."""
    names = {n.rpartition("/")[2] for n in fixes}
    for job in sorted({job for name in names for job in RUN_BY.get(name, ())}):
        label = f"system/{PREFIX}{job}"
        shell.run(["sudo", "launchctl", "bootout", label])
        for _ in range(75):  # Colima takes a while to shut its virtual machine down
            if shell.run(["launchctl", "print", label], quiet=True).code:
                break
            sleep(2)
        else:
            raise Stop(f"{job} didn't stop, so its update wasn't installed")
    # No update of Homebrew's own lists now, or a version could be newer than the one Chris saw.
    must(shell, say, f"security updates: {', '.join(sorted(names))}",
         ["/usr/bin/env", "HOMEBREW_NO_AUTO_UPDATE=1", "HOMEBREW_NO_INSTALL_CLEANUP=1", BREW, "upgrade", "--formula", *fixes])


# --- 2. Try it in the sandpit first (B420) ---------------------------------------------------

REHEARSAL = ["/usr/bin/env", "SANDPIT_NAME=sandpit-rehearsal"]


def rehearse(shell: Shell, say: Callable[[str], None], target: str) -> None:
    """Try exactly `target` in a sandpit of its own. Nothing live is touched, and sudo isn't used."""
    if (Path.home() / ".colima" / "sandpit" / "docker.sock").exists():
        must(shell, say, "your sandpit is stopped to make room. What you changed in it is kept",
             ["scripts/sandpit.sh", "stop"])
    say("...      trying this version in the sandpit first. The live side carries on meanwhile")
    with tempfile.TemporaryDirectory(prefix="rehearsal-") as folder:
        tree = Path(folder) / "code"
        git(shell, "worktree", "add", "--quiet", "--detach", str(tree), target)
        script = str(tree / "scripts" / "sandpit.sh")
        try:
            must(shell, say, "sandpit: this version's own Python", ["uv", "sync", "--locked", "--directory", str(tree)])
            try:
                must(shell, say, "sandpit: the gateway test and the attack both pass", [*REHEARSAL, script, "rehearse"])
            finally:
                if shell.run([*REHEARSAL, script, "clear"]).code:
                    say("note     the trial sandpit didn't stop. To stop it: colima stop --profile sandpit-rehearsal")
        finally:
            shell.run(["git", "worktree", "remove", "--force", str(tree)])


# --- How long it takes ----------------------------------------------------------------------

STEPS = {"tests": "waiting for GitHub", "sandpit": "the sandpit", "quiet": "waiting for the jobs", "install": "install and checks"}


class Times:
    """How long each step took, beside the logs. It only informs, so nothing here can fail an install."""

    def __init__(self, path: Path, clock: Callable[[], float]) -> None:
        self.path, self.clock, self.now = path, clock, dict[str, int]()
        try:
            held = json.loads(path.read_text())
            self.last = {k: int(held[k]) for k in STEPS if k in held}
        except (OSError, ValueError, KeyError, TypeError):
            self.last = {}

    @contextmanager
    def step(self, name: str, say: Callable[[str], None]) -> Iterator[None]:
        if name in self.last and not name.startswith(("tests", "quiet")):  # a wait says nothing about the next one
            say(f"...      {STEPS[name]} took {spoken(self.last[name])} last time")
        began = self.clock()
        yield
        self.now[name] = round(self.clock() - began)
        try:
            self.path.write_text(json.dumps(self.last | self.now) + "\n")
        except OSError:
            pass

    def expected(self) -> str:
        parts = {name: self.last[name] for name in ("sandpit", "install") if name in self.last}
        if not parts:
            return "This install hasn't been timed before."
        each = ", ".join(f"{STEPS[name]} {spoken(seconds)}" for name, seconds in parts.items())
        return f"Last time: {each}. Any waiting is extra, and is said when it starts."

    def total(self) -> str:
        return "Took " + ", ".join(f"{STEPS[name]} {spoken(seconds)}" for name, seconds in self.now.items()) + "."


def spoken(seconds: int) -> str:
    return f"{round(seconds / 60)} min" if seconds >= 60 else f"{seconds} s"


# --- 3. A quiet moment ----------------------------------------------------------------------

def due(timetable: Any, now: datetime, minutes: int = QUIET_MINUTES) -> datetime | None:
    """When a launchd timetable next fires, if that is within `minutes`."""
    entries = timetable if isinstance(timetable, list) else [timetable]
    for ahead in range(minutes + 1):
        t = now + timedelta(minutes=ahead)
        at = {"Minute": t.minute, "Hour": t.hour, "Day": t.day, "Month": t.month, "Weekday": t.isoweekday() % 7}
        for entry in entries:
            if all(at[k] == (v % 7 if k == "Weekday" else v) for k, v in entry.items()):
                return t.replace(second=0, microsecond=0)
    return None


def busy(shell: Shell, now: datetime) -> str | None:
    """Why now is a bad time, or None. Read from the installed jobs, so the list is never stale."""
    for path in sorted(DAEMONS.glob(f"{PREFIX}*.plist")):
        try:
            job = plistlib.loads(path.read_bytes())
        except (OSError, plistlib.InvalidFileException, ValueError) as exc:
            raise Stop(f"can't read when {path.name} runs ({type(exc).__name__})") from None
        name = path.stem.removeprefix(PREFIX)
        timetable = job.get("StartCalendarInterval")
        if timetable and job.get(LOOKS_ONLY) is not True and (at := due(timetable, now)):
            return f"{name} runs at {at:%H:%M}"
        if timetable or job.get("StartInterval", 0) >= 3600:  # one-off work, not a service or a frequent check
            state = shell.run(["launchctl", "print", f"system/{PREFIX}{name}"], quiet=True)
            if job_state.is_running(state.out):
                return f"{name} is running"
    return None


def wait_until_quiet(shell: Shell, say: Callable[[str], None], sleep: Callable[[float], None],
                     now: Callable[[], datetime]) -> None:
    told = None
    while why := busy(shell, now()):
        if why != told:
            say(f"Waiting, because {why}. Nothing has changed yet; Control-C stops here.")
            told = why
        sleep(60)


# --- 4. This Mac's own settings (B222) ------------------------------------------------------

def look_up(shell: Shell) -> dict[str, str]:
    """The settings that OpenTofu, Oracle's own file and Tailscale already know."""
    found: dict[str, Any] = {}
    # Quiet: these values identify our account, so they stay out of the log.
    answer = shell.run(["tofu", "-chdir=infra/oci", "output", "-json"], quiet=True, timeout=120)
    try:
        outputs = {k: v["value"] for k, v in json.loads(answer.out).items()} if answer.code == 0 else {}
        found["report_host"] = str(outputs.get("reporting_apex_url", "")).removeprefix("https://").split("/")[0]
        found["oci_user_ocid"] = outputs.get("mac_user_id")
        found["oci_vault_id"] = outputs.get("vault_id")
        found["oci_compartment_id"] = outputs.get("compartment_id")
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read(Path.home() / ".oci" / "config")
        found["oci_tenancy_ocid"] = config.get("agent-platform", "tenancy", fallback=None)
    except (configparser.Error, OSError):
        pass
    address = shell.run(["tailscale", "ip", "-4", "watchman"], quiet=True, timeout=30)
    found["watchman_tailnet_ip"] = address.out.strip() if address.code == 0 else None
    return {k: v for k, v in found.items() if isinstance(v, str) and SHAPES[k].fullmatch(v)}


def merge_settings(text: str, found: dict[str, str]) -> tuple[str, list[str], list[str]]:
    """The settings file with `found` put in: its new text, what changed, and what is still missing."""
    lines, held, changed = text.splitlines(), set(), []
    out: list[str] = []
    for line in lines:
        key = line.split(":", 1)[0] if re.match(r"\w+\s*:", line) else ""
        key = key.strip()
        if key not in SHAPES:
            out.append(line)
            continue
        old = line.split(":", 1)[1].split(" #", 1)[0].strip().strip("'\"")
        if key in found and key in held:
            changed.append(key)  # written twice, and only one line can count
            continue
        held.add(key)
        if key in found and old != found[key]:
            changed.append(key)
            line = f"{key}: {found[key]}"
        out.append(line)
    for key in SHAPES:
        if key in found and key not in held:
            out.append(f"{key}: {found[key]}")
            held.add(key)
            changed.append(key)
    return "\n".join(out) + "\n", list(dict.fromkeys(changed)), [k for k in SHAPES if k not in held]


def fill_settings(shell: Shell, say: Callable[[str], None], path: Path) -> None:
    found = look_up(shell)
    before = path.read_text() if path.exists() else ""
    after, changed, missing = merge_settings(before, found)
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings-")  # only Chris can read it
        with os.fdopen(fd, "w") as fh:
            fh.write(after)
        os.replace(tmp, path)
        say(f"ok       settings looked up and saved: {', '.join(changed)}")
    else:
        say("ok       this Mac's settings are up to date")
    unknown = [k for k in SHAPES if k not in found and k not in missing]
    if unknown:
        say(f"note     couldn't look up {', '.join(unknown)}, so the saved values are used")
    if missing:
        say(f"note     no value found for {', '.join(missing)}, so what needs them is left out")


# --- 6. The roadmap (B254) ------------------------------------------------------------------

def mark_delivered(shell: Shell, say: Callable[[str], None], now: datetime) -> None:
    """Only after every check has passed. A note that can't be written doesn't fail the install."""
    def read(name: str) -> Any:
        done = shell.run(["sudo", "/bin/cat", str(PAGES / name)], quiet=True)
        return json.loads(done.out) if done.code == 0 else None

    try:
        items = read("items.json")
        dates = read("delivered.json") or {}
        new = [i["id"] for i in items if i.get("built") and "done" not in i and i["id"] not in dates]
        if not new:
            return
        dates |= dict.fromkeys(new, f"{now:%Y-%m-%d}")
        # As the platform account, which owns the folder, so a link planted there can't aim root's write.
        wrote = shell.run(["sudo", "-u", "platform", "/usr/bin/tee", str(PAGES / "delivered.json")],
                          stdin=json.dumps(dates) + "\n", cwd=Path("/"))
        if wrote.code == 0:
            say(f"ok       roadmap marked as live: {', '.join(new)}")
            return
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    say("note     couldn't mark the roadmap, so it still shows these as waiting for their install")


# --- 4 and 5. Install, check, and the kill switch (B221) ------------------------------------

def killswitch(shell: Shell, action: str) -> bool:
    """Turn it on or off, or ask. Returns whether it is on."""
    done = shell.run(["sudo", "-u", "platform", "/opt/homebrew/bin/python3.12", "-E", "-s", "-m",
                      "agent_platform.appliance.killswitch", action, "--file", SWITCH], cwd=LIB)
    said = done.out.strip().splitlines()[-1:] or [""]
    if done.code or not said[0].startswith(("ENGAGED", "off:")):
        raise Stop("the kill switch didn't answer")
    engaged = said[0].startswith("ENGAGED")
    if action != "status" and engaged != (action == "on"):
        raise Stop(f"the kill switch didn't turn {action}")
    return engaged


def switch_stamp(shell: Shell) -> str:
    """Which write of the switch this is. Every write makes a new file, even one that says the same."""
    done = shell.run(["sudo", "-u", "platform", "/usr/bin/stat", "-f", "%i %Fm", SWITCH], cwd=Path("/"))
    if done.code or not done.out.strip():
        raise Stop("can't tell who last changed the kill switch")
    return done.out.strip()


def must(shell: Shell, say: Callable[[str], None], what: str, argv: Sequence[str], *, stdin: str = "") -> None:
    done = shell.run(argv, stdin=stdin)
    if done.code:
        tail = "\n".join(done.out.strip().splitlines()[-25:])
        raise Stop(f"{what} failed. The end of what it said:\n\n{tail}")
    say(f"ok       {what}")


def attested(shell: Shell, since: datetime, sleep: Callable[[float], None]) -> None:
    """The playbook ends by starting the Mac's security check. Wait for that run's result."""
    for _ in range(12):
        done = shell.run(["sudo", "/bin/cat", str(ATTEST)], quiet=True)
        try:
            result = json.loads(done.out)
            if datetime.fromisoformat(result["at"]) >= since:
                if result["passed"] is True:
                    return
                failed = [c["name"] for c in result["checks"] if not c["passed"]]
                raise Stop(f"the Mac's security check failed: {'; '.join(failed)}")
        except (ValueError, KeyError, TypeError):
            pass  # not written yet, or half written
        sleep(10)
    raise Stop("the Mac's security check gave no result")


def try_locks(shell: Shell, say: Callable[[str], None], sleep: Callable[[float], None]) -> None:
    line = ""
    for attempt in range(2):
        done = shell.run(["scripts/chaos-test.sh"])
        line = (done.out.strip().splitlines() or ["no answer"])[-1]
        if "FAILED" in line:  # its exit code only says whether every attempt gave an answer
            break
        if done.code == 0:
            say(f"ok       chaos agent: {line.split(' ', 1)[-1]}")
            return
        if attempt == 0:
            sleep(60)
    raise Stop(f"the chaos agent's test didn't pass: {line}")


def install(shell: Shell, say: Callable[[str], None], target: str, sleep: Callable[[float], None],
            now: Callable[[], datetime], fixes: dict[str, str]) -> None:
    git(shell, "merge", "--quiet", "--ff-only", target)
    if git(shell, "rev-parse", "HEAD") != target:
        raise Stop("this copy of the code isn't at the version you approved")
    fill_settings(shell, say, ROOT / SETTINGS)
    was_on = killswitch(shell, "status")
    started = now().astimezone(UTC).replace(microsecond=0)
    try:
        killswitch(shell, "on")
        stamp = switch_stamp(shell)
        say("ok       kill switch on: the agents are stopped")
        if fixes:
            upgrade_homebrew(shell, say, fixes, sleep)
        say("...      installing. This is the long part, and it is quiet")
        must(shell, say, "install", ["uv", "run", "--locked", "ansible-playbook", "-i", "mac/ansible/inventory.yml",
                                     "mac/ansible/site.yml", "--become-password-file", "-"], stdin=shell.password)
        must(shell, say, "gateway test: it refuses everything it should", ["scripts/gateway-test.sh"])
        for attempt in range(5):  # `ops` needs a minute or two to get its certificate
            sleep(60)
            if attempt == 4 or shell.run(["scripts/ops-test.sh", "check"]).code == 0:
                break
        must(shell, say, "ops agent is ready", ["scripts/ops-test.sh", "check"])
        attested(shell, started, sleep)
        say("ok       the Mac's own security check")
        if was_on:
            say("note     the kill switch was on before this install, so it stays on, and the chaos agent didn't run")
        elif switch_stamp(shell) != stamp:
            say("note     something else turned the kill switch on during the install, so it stays on")
        else:
            killswitch(shell, "off")
            say("ok       kill switch off: the agents are running again")
            try_locks(shell, say, sleep)
        record = shell.run(["sudo", "/usr/bin/tee", str(INSTALLED)], stdin=target + "\n")
        if record.code:
            raise Stop("couldn't record which version is installed")
        mark_delivered(shell, say, now())
    except BaseException:  # Control-C too
        try:
            if not killswitch(shell, "status"):
                killswitch(shell, "on")
            say("\nThe kill switch is ON, so the agents are stopped.")
            if fixes:  # the next run may find nothing new, but the playbook still has to start what was stopped
                say("Some of the Mac's software was being updated. Next time, run scripts/update-mac.sh --again.")
        except (Stop, KeyboardInterrupt):
            say("\nCHECK THE KILL SWITCH: it didn't answer, so it may be off. docs/incident-plan.md has the command.")
        raise


TRIAL = "scripts/model-trial.sh"


def start_trial(trial: str, password: str) -> None:
    """Replace the installer with the trial, handing its `sudo` the password down a pipe.

    Replacing this process takes its memory with it, the password included. The pipe holds the one copy until sudo
    reads it. `sudo -k` with a command neither uses nor leaves a remembered password.
    """
    read, write = os.pipe()
    os.write(write, (password + "\n").encode())  # far smaller than a pipe holds, so this can't block
    os.close(write)
    os.dup2(read, 0)
    os.close(read)
    os.chdir(ROOT)
    os.execv("/bin/bash", ["bash", str(ROOT / TRIAL), trial, "--password-on-stdin"])  # noqa: S606


def keep_sudo(shell: Shell, stop: threading.Event) -> None:
    while not stop.wait(60):
        shell.sudo_ready()


def update(shell: Shell, say: Callable[[str], None], *, list_only: bool = False, again: bool = False,
           sandpit: bool = True,
           ask: Callable[[str], str] = getpass.getpass, sleep: Callable[[float], None] = time.sleep,
           now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
           clock: Callable[[], float] = time.monotonic,
           then: str = "", handover: Callable[[str, str], None] = start_trial) -> int:
    times = Times(shell.log.parent / "last-times.json", clock)
    target = find_target(shell)
    since = last_installed(shell, target)
    say(describe(shell, since, target) + "\n")
    fixes = homebrew_fixes(shell, say)
    if fixes:
        say("Security updates for the Mac's other software:\n\n"
            + "\n".join(f"  - {name} {change}" for name, change in fixes.items()) + "\n")
    if since == target and not again and not fixes:
        if then and not list_only:
            password = ask(f"Nothing to install. To start the model trial ({then}), type your Mac password. "
                           "To stop, just press Return: ")
            if password:
                handover(then, password)
            else:
                say("Stopped. Nothing has changed.")
        return 0
    running, others = check_tests(shell, target)
    if running:
        say("The tests are still running on GitHub."
            + ("" if list_only else " The installer will wait for them after your password."))
    else:
        passed(say, others)
    if list_only:
        return 0
    say(f"\n{times.expected()}")
    also = f" and then start the model trial ({then})" if then else ""
    shell.password = ask(f"\nTo install this{also}, type your Mac password. To stop, just press Return: ")
    if not shell.password:
        say("Stopped. Nothing has changed.")
        return 0
    stop, keeper = threading.Event(), None
    password = ""  # kept for the trial, and only if every check passes
    try:
        shell.run(["sudo", "-k"], quiet=True)  # so an earlier password can't stand in for this yes
        if not shell.sudo_ready():
            raise Stop("that password wasn't accepted")
        shell.run(["sudo", "-k"], quiet=True)  # nothing can use sudo while we wait or rehearse
        if running:
            with times.step("tests", say):
                passed(say, wait_for_tests(shell, say, target, sleep))
        if sandpit:
            try:
                with times.step("sandpit", say):
                    rehearse(shell, say, target)
            except Stop as exc:
                raise Stop(f"{exc}\n\nThe live side has not been touched. If the sandpit itself is at fault and "
                           "this install can't wait, run scripts/update-mac.sh --without-sandpit") from None
        else:
            say("note     NOT tried in the sandpit first, because you said so")
        if not shell.sudo_ready():
            raise Stop("that password wasn't accepted")
        keeper = threading.Thread(target=keep_sudo, args=(shell, stop), daemon=True)
        keeper.start()
        with times.step("quiet", say):
            wait_until_quiet(shell, say, sleep, now)
        with times.step("install", say):
            install(shell, say, target, sleep, now, fixes)
        if then:
            password = shell.password
    finally:
        stop.set()
        if keeper:
            keeper.join()  # or it could renew sudo after the line below has ended it
        shell.password = ""
        shell.run(["sudo", "-k"], quiet=True)
    say(f"\n{times.total()}")
    say("INSTALLED. Every check passed.")
    if then:
        mark_findings(shell, say)  # now, because nothing of the installer is left once the trial starts
        say(f"\nStarting the model trial ({then}).")
        try:
            handover(then, password)
        except OSError as exc:
            raise Stop(f"the install is done, but the model trial couldn't be started ({type(exc).__name__}). "
                       f"Run {TRIAL} {then}") from None
    return 0


def mark_findings(shell: Shell, say: Callable[[str], None]) -> None:
    """Mark the approved SonarQube findings (B248), if this Mac holds the key. It never fails an install."""
    done = shell.run(["scripts/sonar-reviews.sh", "--if-stored"], quiet=True, timeout=180)
    if done.code:
        say("\nThe SonarQube findings could not be marked. The install is not affected. Paste this to Claude:")
    if done.out.strip():
        say(done.out.strip())


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/update-mac.sh", description="Install what has been merged.")
    parser.add_argument("--list", action="store_true", help="only show what is new")
    parser.add_argument("--again", action="store_true", help="install even if nothing is new")
    parser.add_argument("--without-sandpit", action="store_true",
                        help="install without trying it in the sandpit first, for when the sandpit is broken")
    parser.add_argument("--then", metavar="TRIAL", default="",
                        help="once every check has passed, run scripts/model-trial.sh TRIAL, on the same password")
    args = parser.parse_args(None if argv is None else list(argv))
    if args.then and not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", args.then):
        parser.error("--then takes what scripts/model-trial.sh takes, such as baseline")
    if sys.platform != "darwin" or os.geteuid() == 0:
        print("Run this on the Mac, from your own account, without sudo.", file=sys.stderr)
        return 2
    os.environ.pop("PYTHONPATH", None)  # scripts/update-mac.sh sets it for this program alone
    logs = Path.home() / "Library" / "Logs" / "agent-platform"
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (logs / "update.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("Another install is already running.", file=sys.stderr)
            return 1
        shell = Shell(logs / f"update-{datetime.now():%Y-%m-%d-%H%M%S}.log")
        shell.log.touch(mode=0o600)

        def say(line: str) -> None:
            print(line, flush=True)
            with shell.log.open("a") as fh:
                fh.write(line + "\n")

        try:
            result = update(shell, say, list_only=args.list, again=args.again,
                            sandpit=not args.without_sandpit, then=args.then)
            if result == 0 and not args.list:
                mark_findings(shell, say)
            return result
        except Stop as exc:
            say(f"\nSTOPPED: {exc}\n\nPaste this to Claude. The full log is {shell.log}")
        except (KeyboardInterrupt, EOFError):
            say("\nSTOPPED by you.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
