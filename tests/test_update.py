"""The one-command installer (B220 to B222), with stand-ins for everything it runs on the Mac."""

from __future__ import annotations

import json
import plistlib
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from agent_platform.host import update as u

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
PASSWORD = "correct horse"  # noqa: S105
OLD, NEW = "a" * 40, "b" * 40
HOST = "abc123-platformrpt.adb.uk-london-1.oraclecloudapps.com"
GREEN = [{"name": n, "status": "completed", "conclusion": "success", "app": {"slug": "github-actions"}}
         for n in sorted(u.REQUIRED)]


class Mac(u.Shell):
    """Answers like the Mac. `breaks` names a command that fails; `during` runs as it starts."""

    def __init__(self, tmp_path, breaks="", on=False, during=None, chaos="53 tried, 53 held"):
        super().__init__(tmp_path / "log")
        self.breaks, self.on, self.during, self.chaos = breaks, on, during or {}, chaos
        self.writes, self.head, self.calls, self.checks = 1, OLD, [], GREEN
        self.attest = {"at": NOW.isoformat(), "passed": True, "checks": []}
        self.recorded = None
        self.accepts = PASSWORD
        self.flawed, self.outdated, self.loaded = [], [], set()

    def flip(self, on):
        self.on, self.writes = on, self.writes + 1

    def fetch(self, url):
        if url == u.FLAWED:
            return {"data": {"result": [{"metric": {"program": p}} for p in self.flawed]}}
        assert NEW in url  # the commit in the list, not whatever main is by then
        return {"check_runs": self.checks}

    def run(self, argv, *, stdin="", cwd=u.ROOT, quiet=False, timeout=None):
        line = " ".join(argv)
        self.calls.append((line, stdin))
        for word, act in self.during.items():
            if word in line:
                act(self)
        code, out = (1, "it broke") if self.breaks and self.breaks in line else self.answer(argv, line, stdin)
        if not quiet:
            with self.log.open("a") as fh:
                fh.write(f"{line}\n{out}\n")
        return u.Done(code, out)

    def answer(self, argv, line, stdin):
        if argv[0] == "git":
            if "merge --quiet" in line:
                self.head = argv[-1]
            return 0, {"rev-parse --abbrev-ref HEAD": "main", "rev-parse origin/main": NEW,
                       "rev-parse HEAD": self.head}.get(" ".join(argv[1:]), "")
        if "killswitch" in line and "python3.12" in line:
            if "status" not in argv:
                self.flip("on" in argv)
            return 0, "ENGAGED: all agent traffic is refused" if self.on else "off: policy applies"
        if "stat" in line and u.SWITCH in line:
            return 0, f"{self.writes} 1.5"
        if "sudo -S" in line:
            return (0 if stdin == self.accepts + "\n" else 1), ""
        if str(u.ATTEST) in line:
            return 0, json.dumps(self.attest)
        if line.startswith(f"{u.BREW} outdated"):
            return 0, json.dumps({"formulae": [
                {"name": n, "installed_versions": ["1.0"], "current_version": "1.1"} for n in self.outdated]})
        if "launchctl bootout" in line:
            self.loaded.discard(argv[-1])
        if "launchctl print" in line:
            return (0 if argv[-1] in self.loaded else 113), ""
        if "tee" in line:
            self.recorded = stdin.strip()
        if "tofu" in line:
            return 0, json.dumps({"reporting_apex_url": {"value": f"https://{HOST}/ords/apex"}})
        if "chaos-test" in line:
            return 0, f"container noise\n2026-12-24T10:20:00+00:00 {self.chaos}"
        return 0, ""

    def order(self, *words):
        return [w for line, _ in self.calls for w in words if w in line]


@pytest.fixture
def go(tmp_path, monkeypatch):
    """Runs one update. Returns what Chris saw, and the exit code or the reason it stopped."""
    monkeypatch.setattr(u, "ROOT", tmp_path)
    monkeypatch.setattr(u, "DAEMONS", tmp_path / "daemons")
    monkeypatch.setattr(u, "INSTALLED", tmp_path / "installed")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    def run(mac, answer=PASSWORD, **options):
        said, ask = [], options.pop("ask", lambda _: answer)
        try:
            result = u.update(mac, said.append, ask=ask, sleep=lambda _: None,
                              now=lambda: NOW, **options)
        except (u.Stop, KeyboardInterrupt) as exc:
            result = str(exc) or type(exc).__name__
        return result, "\n".join(said)

    return run


STEPS = ("merge --quiet", "killswitch on", "ansible-playbook", "gateway-test", "ops-test", "attest-latest",
         "killswitch off", "chaos-test", "tee")


def test_everything_happens_in_order_and_the_switch_comes_back_off(go, tmp_path):
    mac = Mac(tmp_path)
    result, said = go(mac)
    assert result == 0
    order = [w for w in mac.order(*STEPS)]
    assert list(dict.fromkeys(order)) == list(STEPS)
    assert not mac.on
    assert (mac.head, mac.recorded) == (NEW, NEW)
    assert said.strip().endswith("INSTALLED. Every check passed.")


@pytest.mark.parametrize("breaks", ["ansible-playbook", "gateway-test", "ops-test", "attest-latest", "chaos-test"])
def test_a_failure_stops_there_with_the_switch_on(go, tmp_path, breaks):
    mac = Mac(tmp_path, breaks=breaks)
    result, said = go(mac)
    assert result != 0
    assert mac.on
    assert mac.recorded is None
    assert "The kill switch is ON" in said
    later = STEPS[STEPS.index(breaks) + 1:]
    assert not mac.order(*later) or breaks == "chaos-test"


def test_a_failed_security_check_or_an_old_result_is_not_a_pass(go, tmp_path):
    mac = Mac(tmp_path)
    mac.attest = {"at": NOW.isoformat(), "passed": False, "checks": [{"name": "Firewall is on", "passed": False}]}
    assert "Firewall is on" in go(mac)[0]
    assert mac.on
    mac = Mac(tmp_path)
    mac.attest["at"] = "2026-12-24T02:30:00+00:00"  # last night's
    assert "no result" in go(mac)[0]
    assert mac.on


def test_a_lock_that_gives_way_turns_the_switch_back_on(go, tmp_path):
    mac = Mac(tmp_path, chaos="FAILED  53 tried, 52 held. Got through: x")  # with exit code 0, as the real one has
    result, _ = go(mac)
    assert "52 held" in result
    assert mac.on
    assert mac.recorded is None


def test_the_version_is_tried_in_a_sandpit_before_anything_live_is_touched(go, tmp_path):
    mac = Mac(tmp_path)
    assert go(mac)[0] == 0
    order = mac.order("sudo -k", "worktree add", "sandpit.sh rehearse", "sandpit.sh clear", "worktree remove",
                      "merge --quiet", "killswitch on")
    assert order[:2] == ["sudo -k", "sudo -k"]  # sudo is locked before the new version's code runs
    assert list(dict.fromkeys(order[2:]))[:4] == ["worktree add", "sandpit.sh rehearse", "sandpit.sh clear", "worktree remove"]
    add = next(line for line, _ in mac.calls if "worktree add" in line)
    assert add.endswith(NEW)  # the commit that was approved, and no other
    assert all(PASSWORD not in stdin for line, stdin in mac.calls if "sandpit" in line or "uv sync" in line)


@pytest.mark.parametrize("breaks", ["worktree add", "uv sync", "sandpit.sh rehearse"])
def test_a_failed_rehearsal_leaves_the_live_side_alone(go, tmp_path, breaks):
    mac = Mac(tmp_path, breaks=breaks)
    result, said = go(mac)
    assert "The live side has not been touched" in result
    assert "--without-sandpit" in result
    assert not mac.order(*STEPS)
    assert not mac.on
    assert "The kill switch is ON" not in said
    assert mac.order("worktree remove") or breaks == "worktree add"


def test_the_sandpit_can_be_left_out_by_asking_and_it_says_so(go, tmp_path):
    mac = Mac(tmp_path)
    result, said = go(mac, sandpit=False)
    assert result == 0
    assert "NOT tried in the sandpit" in said
    assert not mac.order("sandpit.sh", "worktree add")


def test_your_own_sandpit_is_stopped_first_to_make_room(go, tmp_path):
    socket = tmp_path / ".colima" / "sandpit" / "docker.sock"
    socket.parent.mkdir(parents=True)
    socket.touch()
    mac = Mac(tmp_path)
    result, said = go(mac)
    assert result == 0
    assert mac.order("sandpit.sh stop", "sandpit.sh rehearse") == ["sandpit.sh stop", "sandpit.sh rehearse"]
    assert "is kept" in said


def test_the_switch_stays_on_if_it_was_on_before(go, tmp_path):
    mac = Mac(tmp_path, on=True)
    result, said = go(mac)
    assert (result, mac.on, mac.recorded) == (0, True, NEW)
    assert "it stays on" in said
    assert not mac.order("chaos-test", "killswitch off")


def test_the_switch_stays_on_if_anything_else_turned_it_on_during_the_install(go, tmp_path):
    mac = Mac(tmp_path, during={"gateway-test": lambda m: m.flip(True)})
    result, said = go(mac)
    assert (result, mac.on) == (0, True)
    assert "something else turned the kill switch on" in said
    assert not mac.order("chaos-test", "killswitch off")


def test_control_c_leaves_the_switch_on(go, tmp_path):
    def interrupt(_):
        raise KeyboardInterrupt

    mac = Mac(tmp_path, during={"ansible-playbook": interrupt})
    result, said = go(mac)
    assert result == "KeyboardInterrupt"
    assert mac.on
    assert "The kill switch is ON" in said


def test_a_switch_that_does_not_answer_is_said_plainly(go, tmp_path):
    mac = Mac(tmp_path, during={"ansible-playbook": lambda m: setattr(m, "breaks", "python3.12")})
    result, said = go(mac)
    assert result != 0
    assert "CHECK THE KILL SWITCH" in said


@pytest.mark.parametrize("answer", ["", "wrong"])
def test_no_yes_means_nothing_changes(go, tmp_path, answer):
    mac = Mac(tmp_path)
    go(mac, answer=answer)
    assert not mac.order(*STEPS)
    assert mac.head == OLD


def test_the_yes_is_a_fresh_password_that_reaches_only_sudo_and_the_playbook(go, tmp_path):
    mac = Mac(tmp_path)
    _, said = go(mac)
    assert mac.order("sudo -k", "sudo -S")[:2] == ["sudo -k", "sudo -S"]
    assert mac.calls[-1][0] == "sudo -k"
    assert mac.password == ""
    assert PASSWORD not in said + mac.log.read_text() + "".join(line for line, _ in mac.calls)
    given = [line for line, stdin in mac.calls if PASSWORD in stdin]
    assert all(line.startswith("sudo -S") or "--become-password-file -" in line for line in given)


@pytest.mark.parametrize(("change", "why"), [
    ({"conclusion": "failure"}, "failed on GitHub"),
    ({"conclusion": "cancelled"}, "something newer was merged"),
    ({"status": "in_progress", "conclusion": None}, "hadn't finished"),
    ({"name": "something else"}, "hadn't finished"),  # the check never started
    ({"app": {"slug": "an-impostor"}}, "hadn't finished"),
])
def test_only_a_commit_whose_tests_passed_is_offered(go, tmp_path, change, why):
    mac = Mac(tmp_path)
    mac.checks = [GREEN[0] | change, *GREEN[1:]]
    assert why in go(mac)[0]
    assert not mac.order(*STEPS)


RUNNING = [GREEN[0] | {"status": "in_progress", "conclusion": None}, *GREEN[1:]]


def later(mac, *answers):
    """GitHub gives each of `answers` in turn, and then keeps to the last."""
    queue, was = list(answers), mac.fetch

    def fetch(url):
        if url == u.FLAWED:
            return was(url)
        now = queue.pop(0) if len(queue) > 1 else queue[0]
        mac.calls.append(("github", ""))
        if isinstance(now, Exception):
            raise now
        return {"check_runs": now}

    mac.fetch = fetch


def test_running_tests_are_waited_for_after_the_yes(go, tmp_path):
    mac = Mac(tmp_path)
    later(mac, RUNNING, RUNNING, OSError("no network"), GREEN)
    result, said = go(mac)
    assert result == 0 and "You can leave this running" in said and mac.recorded == NEW
    # sudo is locked again for as long as the wait lasts
    seen = mac.order("sudo -S", "sudo -k", "github", "killswitch on")
    assert seen[:8] == ["github", "sudo -k", "sudo -S", "sudo -k", "github", "github", "github", "sudo -S"]


def test_a_test_that_fails_during_the_wait_stops_the_install(go, tmp_path):
    mac = Mac(tmp_path)
    later(mac, RUNNING, [GREEN[0] | {"conclusion": "failure"}, *GREEN[1:]], GREEN)
    assert "failed on GitHub" in go(mac)[0]
    assert not mac.order(*STEPS) and mac.head == OLD and mac.password == ""


def test_the_wait_for_tests_ends(go, tmp_path):
    mac = Mac(tmp_path)
    later(mac, RUNNING)
    assert "after 45 minutes" in go(mac)[0]
    assert len(mac.order("github")) == 31 and not mac.order(*STEPS)


def test_the_list_only_says_the_tests_are_running(go, tmp_path):
    mac = Mac(tmp_path)
    mac.checks = RUNNING
    result, said = go(mac, list_only=True)
    assert result == 0 and "still running" in said and "wait for them" not in said


def test_other_failed_checks_are_mentioned(go, tmp_path):
    mac = Mac(tmp_path)
    mac.checks = [*GREEN, GREEN[0] | {"name": "scorecard", "conclusion": "failure"}]
    result, said = go(mac, list_only=True)
    assert result == 0
    assert "scorecard" in said
    assert not mac.order(*STEPS)


def test_nothing_new_installs_nothing_unless_asked(go, tmp_path):
    (tmp_path / "installed").write_text(NEW + "\n")
    mac = Mac(tmp_path)
    result, said = go(mac)
    assert (result, mac.order(*STEPS)) == (0, [])
    assert "Nothing new" in said
    assert go(mac, again=True)[0] == 0
    assert mac.recorded == NEW


# --- security updates for Homebrew's software (B238) -------------------------------------------

def test_a_flawed_package_is_listed_then_updated_before_the_playbook(go, tmp_path):
    """Even when nothing new was merged. Its job is stopped first, and only flawed packages are touched."""
    (tmp_path / "installed").write_text(NEW + "\n")
    mac = Mac(tmp_path)
    mac.flawed, mac.outdated = ["colima", "jq"], ["colima", "gh"]
    mac.loaded = {"system/dev.agent-platform.colima"}
    result, said = go(mac)
    assert result == 0
    assert "  - colima 1.0 -> 1.1" in said and "gh" not in said.split() and "jq" not in said.split()
    order = mac.order("sudo -S", "killswitch on", "bootout", "brew upgrade", "ansible-playbook", "killswitch off")
    assert list(dict.fromkeys(order)) == ["sudo -S", "killswitch on", "bootout", "brew upgrade", "ansible-playbook",
                                          "killswitch off"]
    [upgrade] = [line for line, _ in mac.calls if "brew upgrade" in line]
    assert upgrade.endswith("upgrade --formula colima") and "HOMEBREW_NO_AUTO_UPDATE=1" in upgrade


def test_without_a_yes_homebrew_is_left_alone(go, tmp_path):
    mac = Mac(tmp_path)
    mac.flawed = mac.outdated = ["colima"]
    assert go(mac, answer="")[0] == 0 and go(mac, list_only=True)[0] == 0
    assert mac.order("brew upgrade", "bootout") == []


@pytest.mark.parametrize("breaks", ["brew upgrade", "ansible-playbook"])
def test_a_failed_update_says_how_to_start_things_again(go, tmp_path, breaks):
    mac = Mac(tmp_path, breaks=breaks)
    mac.flawed = mac.outdated = ["colima"]
    result, said = go(mac)
    assert result != 0 and mac.on and "--again" in said


def test_a_job_that_will_not_stop_keeps_its_old_version(go, tmp_path, monkeypatch):
    mac = Mac(tmp_path)
    mac.flawed = mac.outdated = ["colima"]
    monkeypatch.setattr(mac, "loaded", frozenset({"system/dev.agent-platform.colima"}))
    monkeypatch.setattr(mac, "answer", lambda argv, line, stdin, was=mac.answer: (0, "") if "launchctl" in line
                        else was(argv, line, stdin))
    result, _ = go(mac)
    assert "colima didn't stop" in result and mac.on and not mac.order("brew upgrade")


def test_an_install_goes_ahead_when_homebrew_or_prometheus_does_not_answer(go, tmp_path, monkeypatch):
    mac = Mac(tmp_path)
    monkeypatch.setattr(mac, "fetch", lambda url, was=mac.fetch: {} if url == u.FLAWED else was(url))
    result, said = go(mac)
    assert result == 0 and "left as it is" in said


def test_an_odd_package_name_never_reaches_brew(go, tmp_path):
    mac = Mac(tmp_path)
    mac.flawed = mac.outdated = ["--force", "a b"]
    assert go(mac)[0] == 0 and not mac.order("brew upgrade")


def test_the_jobs_it_stops_are_ones_the_playbook_starts():
    daemons = set(re.findall(r"daemon_name: (\S+)", "".join(
        p.read_text() for p in (ROOT / "mac/ansible/roles").glob("*/tasks/main.yml"))))
    assert {job for jobs in u.RUN_BY.values() for job in jobs} <= daemons


# --- the list, against a real repository ------------------------------------------------------

def commit(repo, title, *paths):
    for path in paths:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(title)
    done = lambda *a: subprocess.run(  # noqa: E731
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *a],
        cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    done("add", "-A")
    done("commit", "-q", "-m", title)
    return done("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    here = tmp_path / "repo"
    here.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=here, check=True)
    shell = u.Shell(tmp_path / "log")
    run = shell.run
    monkeypatch.setattr(shell, "run", lambda argv, **k: run(argv, **{**k, "cwd": here}))
    return here, shell


def test_the_list_points_out_changes_to_the_locks_and_what_it_will_not_do(repo):
    here, shell = repo
    first = commit(here, "Start", "README.md")
    second = commit(here, "Say more", "docs/a.md")
    assert "locks" not in u.describe(shell, first, second)
    third = commit(here, "Open a door", "config/agents.yaml", "apex/page.sql", "infra/oci/network.tf")
    said = u.describe(shell, first, third)
    assert "Say more" in said and "Open a door" in said and "Start" not in said
    assert "  - config/agents.yaml" in said
    assert "scripts/reporting-db.sh" in said and "OpenTofu plan" in said


def test_moving_a_lock_out_of_its_folder_is_still_pointed_out(repo):
    here, shell = repo
    first = commit(here, "Start", "mac/appliance/policy.rego")
    (here / "mac/appliance/policy.rego").rename(here / "elsewhere.rego")
    assert "  - mac/appliance/" in u.describe(shell, first, commit(here, "Move it"))


def test_without_a_record_the_list_says_so(repo):
    here, shell = repo
    assert "no record of the last install" in u.describe(shell, None, commit(here, "Start", "a"))


def test_hand_made_changes_or_another_branch_stop_it(repo):
    here, shell = repo
    commit(here, "Start", "a")
    (here / "a").write_text("edited")
    with pytest.raises(u.Stop, match="changed by hand"):
        u.find_target(shell)
    subprocess.run(["git", "checkout", "-q", "-b", "other"], cwd=here, check=True)
    with pytest.raises(u.Stop, match="main branch"):
        u.find_target(shell)


def test_the_paths_and_checks_it_names_are_real():
    for path in [*u.LOCKS, *(p for starts, _ in u.EXTRA for p in starts)]:
        assert (ROOT / path).exists(), path
    rules = "".join(p.read_text() for p in (ROOT / "infra/github").glob("*.tf"))
    jobs = {job.get("name", key) for path in (ROOT / ".github/workflows").glob("*.yml")
            for key, job in yaml.safe_load(path.read_text())["jobs"].items()}
    assert jobs >= {re.sub(r"^analyse \(.*", "analyse", name) for name in u.REQUIRED}  # one job for each language
    assert all(f'"{name}"' in rules for name in u.REQUIRED)


# --- waiting for a gap ------------------------------------------------------------------------

@pytest.mark.parametrize(("hour", "minute", "found"), [
    (5, 44, None), (5, 45, "06:30"), (6, 30, "06:30"), (6, 31, None)])
def test_a_timed_job_is_due_for_45_minutes_before_it_runs(hour, minute, found):
    at = u.due({"Hour": 6, "Minute": 30}, NOW.replace(hour=hour, minute=minute))
    assert (f"{at:%H:%M}" if at else None) == found


def test_weekdays_and_midnight():
    saturday = datetime(2026, 12, 26, 7, 30, tzinfo=UTC)
    job = {"Weekday": 6, "Hour": 8, "Minute": 0}
    assert u.due(job, saturday)
    assert not u.due(job, saturday.replace(day=27))
    assert u.due([{"Weekday": 7, "Hour": 0, "Minute": 10}], saturday.replace(hour=23, minute=40))  # 7 is Sunday too


def test_it_waits_for_a_job_that_is_due_or_running(tmp_path, monkeypatch):
    monkeypatch.setattr(u, "DAEMONS", tmp_path)

    def job(name, **keys):
        (tmp_path / f"{u.PREFIX}{name}.plist").write_bytes(plistlib.dumps({"Label": u.PREFIX + name, **keys}))

    running = {"prices", "heartbeat", "colima"}

    class Launchd(u.Shell):
        def run(self, argv, **_):
            return u.Done(0, "\tstate = running\n" if argv[-1].rsplit(".", 1)[-1] in running else "\tstate = waiting\n")

    shell = Launchd(tmp_path / "log")
    job("heartbeat", StartInterval=60)  # a service or a frequent check is never a reason to wait
    job("colima", KeepAlive=True)
    assert u.busy(shell, NOW) is None
    job("prices", StartInterval=3600)
    assert u.busy(shell, NOW) == "prices is running"
    running.clear()
    assert u.busy(shell, NOW) is None
    job("chaos", StartCalendarInterval={"Hour": 10, "Minute": 30})
    clock = iter([NOW, NOW, NOW.replace(minute=31)])
    said, slept = [], []
    u.wait_until_quiet(shell, said.append, slept.append, lambda: next(clock))
    assert slept == [60, 60]
    assert len(said) == 1 and "chaos runs at 10:30" in said[0]


def test_a_job_that_only_looks_holds_an_install_up_only_while_it_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(u, "DAEMONS", tmp_path)

    def job(**keys):
        (tmp_path / f"{u.PREFIX}patching.plist").write_bytes(
            plistlib.dumps({"StartCalendarInterval": {"Hour": 10, "Minute": 30}, **keys}))

    state = ["waiting"]

    class Launchd(u.Shell):
        def run(self, argv, **_):
            return u.Done(0, f"\tstate = {state[0]}\n")

    shell = Launchd(tmp_path / "log")
    job(**{u.LOOKS_ONLY: True})
    assert u.busy(shell, NOW) is None
    state[0] = "running"
    assert u.busy(shell, NOW) == "patching is running"
    state[0] = "waiting"
    for unclear in ({}, {u.LOOKS_ONLY: False}, {u.LOOKS_ONLY: "yes"}):  # anything but a plain yes waits
        job(**unclear)
        assert u.busy(shell, NOW) == "patching runs at 10:30"


def test_only_the_two_checks_say_they_only_look():
    """A job added here must be harmless if it starts while the Mac is half installed (B320)."""
    marked = {p.name.removesuffix(".plist.j2") for p in (u.ROOT / "mac/ansible/roles").glob("*/templates/*.plist.j2")
              if re.search(rf"<key>{u.LOOKS_ONLY}</key>\s*<true/>", p.read_text())}
    assert marked == {"patching", "infrastructure"}


# --- settings (B222) --------------------------------------------------------------------------

# Put together here, because test_repo_hygiene.py refuses anything that looks like a real one.
VAULT = "ocid1" + ".vault.oc1.uk-london-1.abc.def"
TAILNET = "100." + "1.1.1", "100." + "2.2.2"


def test_settings_are_filled_in_and_everything_else_is_kept():
    old, new = TAILNET
    before = f"# mine\noci_vault_id: '{VAULT}'\nwatchman_tailnet_ip: {old}\nlocal_model_variant: 4bit\n"
    after, changed, missing = u.merge_settings(
        before, {"oci_vault_id": VAULT, "watchman_tailnet_ip": new, "report_host": HOST})
    assert changed == ["watchman_tailnet_ip", "report_host"]
    assert missing == ["oci_user_ocid", "oci_tenancy_ocid", "oci_compartment_id"]
    assert after.startswith(f"# mine\noci_vault_id: '{VAULT}'\n")
    assert yaml.safe_load(after) == {"oci_vault_id": VAULT, "watchman_tailnet_ip": new,
                                     "local_model_variant": "4bit", "report_host": HOST}
    assert u.merge_settings(after, {"report_host": HOST})[:2] == (after, [])


def test_a_setting_written_twice_ends_up_once():
    after, changed, _ = u.merge_settings("report_host: x\nreport_host: y\n", {"report_host": HOST})
    assert (after, changed) == (f"report_host: {HOST}\n", ["report_host"])


def test_a_value_of_the_wrong_shape_is_never_written(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    class Odd(u.Shell):
        def run(self, argv, **_):
            return u.Done(0, json.dumps({"reporting_apex_url": {"value": "https://evil.example/x"}, "vault_id": {
                "value": f"{VAULT}\nroot: true"}}) if argv[0] == "tofu" else "no such device")

    assert u.look_up(Odd(tmp_path / "log")) == {}


def test_the_address_is_saved_but_never_shown_or_logged(go, tmp_path):
    mac = Mac(tmp_path)
    _, said = go(mac)
    saved = tmp_path / u.SETTINGS
    assert yaml.safe_load(saved.read_text()) == {"report_host": HOST}
    assert saved.stat().st_mode & 0o077 == 0
    assert "report_host" in said
    assert HOST not in said + mac.log.read_text()


def test_a_failed_look_up_keeps_what_is_saved(go, tmp_path):
    saved = tmp_path / u.SETTINGS
    saved.parent.mkdir(parents=True)
    saved.write_text(f"report_host: {HOST}\n")
    result, said = go(Mac(tmp_path, breaks="tofu"))
    assert result == 0
    assert saved.read_text() == f"report_host: {HOST}\n"
    assert "couldn't look up report_host" in said


# --- the real commands ------------------------------------------------------------------------

def test_the_wrapper_starts_this_module_and_leaves_no_compiled_files():
    text = (ROOT / "scripts/update-mac.sh").read_text()
    assert subprocess.run(["bash", "-n", str(ROOT / "scripts/update-mac.sh")], check=False).returncode == 0
    assert re.search(r"^exec /opt/homebrew/bin/python3\.12 -B -s -m agent_platform\.host\.update ", text, re.M)


def test_the_playbook_gets_the_password_through_standard_input(tmp_path):
    """With the real ansible-playbook and a stand-in for sudo, which asks as the real one does."""
    sudo = tmp_path / "sudo"
    sudo.write_text(f"""#!/bin/bash
for a in "$@"; do case "$a" in "[sudo via ansible"*) printf '%s' "$a" >&2 ;; esac; done
read -r given; printf '%s' "$given" > {tmp_path}/given
while [[ $1 != /bin/sh ]]; do shift; done
exec "$@"
""")
    sudo.chmod(0o755)
    book = tmp_path / "book.yml"
    book.write_text("[{hosts: localhost, connection: local, gather_facts: false, tasks: [{command: 'true', become: true, become_user: nobody}]}]")
    beside = Path(sys.executable).parent / "ansible-playbook"
    playbook = str(beside) if beside.exists() else shutil.which("ansible-playbook")
    assert playbook, "ansible-playbook not found: install requirements/dev.txt"
    done = u.Shell(tmp_path / "log").run(
        [playbook, "-i", "localhost,", str(book), "--become-password-file", "-", "-e", f"ansible_become_exe={sudo}"],
        stdin=PASSWORD)
    assert done.code == 0, done.out
    assert (tmp_path / "given").read_text() == PASSWORD
    assert PASSWORD not in (tmp_path / "log").read_text()


def test_it_says_how_long_the_last_install_took(go, tmp_path):
    ticks = iter(range(0, 100_000, 300))
    first = go(Mac(tmp_path), clock=lambda: next(ticks))[1]
    assert "This install hasn't been timed before." in first and "install and checks 5 min." in first
    second = go(Mac(tmp_path))[1]
    assert "Last time: the sandpit 5 min, install and checks 5 min." in second
    assert "the sandpit took 5 min last time" in second
    (tmp_path / "last-times.json").write_text("not json")
    assert go(Mac(tmp_path))[0] == 0


def test_one_password_covers_the_install_and_then_the_trial(go, tmp_path):
    handed = []
    mac = Mac(tmp_path)
    asked = []
    result, said = go(mac, ask=lambda prompt: asked.append(prompt) or PASSWORD, then="baseline",
                      handover=lambda *what: handed.append((what, len(mac.calls))))
    assert result == 0 and len(asked) == 1 and "then start the model trial (baseline)" in asked[0]
    [(what, after)] = handed
    assert what == ("baseline", PASSWORD) and PASSWORD not in said
    # Everything the installer does with sudo is over, and its remembered password gone, before the trial starts.
    assert [line for line, _ in mac.calls[:after] if line.startswith("sudo")][-1] == "sudo -k"


def test_a_failed_install_starts_no_trial(go, tmp_path):
    handed = []
    result, _ = go(Mac(tmp_path, breaks="gateway-test"), then="baseline", handover=lambda *a: handed.append(a))
    assert isinstance(result, str) and not handed


def test_the_password_reaches_the_trial_down_a_pipe_and_not_as_a_word(monkeypatch, tmp_path):
    seen = {}
    real = u.os  # stand in for the module's `os` alone: pytest needs the real dup2
    monkeypatch.setattr(u, "os", SimpleNamespace(
        pipe=real.pipe, write=real.write, close=real.close, chdir=lambda path: None,
        dup2=lambda read, to: seen.update(piped=real.read(read, 100), to=to),
        execv=lambda path, argv: seen.update(argv=argv)))
    u.start_trial("baseline", PASSWORD)
    assert seen["piped"] == f"{PASSWORD}\n".encode() and seen["to"] == 0
    assert PASSWORD not in " ".join(seen["argv"]) and seen["argv"][2:] == ["baseline", "--password-on-stdin"]
    script = (u.ROOT / u.TRIAL).read_text()
    assert 'sudo=(sudo -k -S -p "")' in script and 'exec "${sudo[@]}" /opt/agent-platform/venv/bin/python' in script
