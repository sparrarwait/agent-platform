"""Host attestation for the Mac mini: "is the door still shut?" (decisions X2, B30).

Every check runs a command and judges its output. Commands go through an injectable
runner, so CI tests the judging logic with recorded outputs (a hardened Mac and a
drifted one) while the Mac runs the real commands nightly as root.

Fail closed: a check whose command is missing, errors or prints something unexpected
is a FAIL, never a skip.

    cd /opt/agent-platform/lib && sudo python3.12 -E -s -m agent_platform.host.attest

Standard library only, so root never imports anything from a user-writable location.
"""

from __future__ import annotations

import argparse
import grp
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

PLATFORM_USER = "platform"
PLATFORM_GROUP = "agent-platform"  # the platform user's readers group (B27)
PLATFORM_HOME = f"/Users/{PLATFORM_USER}"
DATA_DIRS = ("journal", "marketdata", "models", "staging", "duckdb-spill", "journal-snapshot")
LAUNCHD_PREFIX = "dev.agent-platform"
FIREWALL = "/usr/libexec/ApplicationFirewall/socketfilterfw"

PMSET_REQUIRED = {"sleep": "0", "disksleep": "0", "autorestart": "1", "powernap": "0"}
SOFTWAREUPDATE_REQUIRED = (
    "AutomaticCheckEnabled",
    "AutomaticDownload",
    "CriticalUpdateInstall",
    "ConfigDataInstall",
)
SSHD_REQUIRED = {
    "permitrootlogin": "no",
    "passwordauthentication": "no",
    "kbdinteractiveauthentication": "no",
    "x11forwarding": "no",
    "allowtcpforwarding": "no",
}

# Processes allowed to listen on a non-loopback address, and on which ports ("*" = any).
# Remote Login is off (B56: Chris works at the Mac's own keyboard), so port 22 is drift too.
# rapportd is Apple's Continuity daemon: its port is random, and the firewall's stealth
# mode hides it. Anything else listening is drift.
ALLOWED_LISTENERS: dict[str, set[str]] = {
    "rapportd": {"*"},
    "tailscaled": {"*"},
}
# Tailscale's address ranges are only reachable over the tailnet (B4), so they count as private.
TAILNET_V4 = ipaddress.ip_network((0x64400000, 10))  # the CGNAT range Tailscale uses
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str


Runner = Callable[[Sequence[str]], Result]


def run_command(cmd: Sequence[str]) -> Result:
    """Run a command with a fixed environment. A missing command is a failure, not a skip."""
    try:
        proc = subprocess.run(  # noqa: S603 - commands are constants in this module
            list(cmd),
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C"},
            check=False,
        )
    except (FileNotFoundError, PermissionError, subprocess.TimeoutExpired) as exc:
        return Result(127, f"{type(exc).__name__}: {exc}")
    return Result(proc.returncode, proc.stdout + proc.stderr)


@dataclass(frozen=True)
class Check:
    name: str
    cmd: tuple[str, ...]
    passes: Callable[[Result], bool]
    hint: str
    saw: Callable[[str], str] | None = None  # what to show on failure; default: the first line


@dataclass
class Outcome:
    name: str
    passed: bool
    hint: str
    output: str = field(repr=False)


# --- judging helpers -------------------------------------------------------------------


def _contains(text: str) -> Callable[[Result], bool]:
    return lambda r: r.returncode == 0 and text in r.stdout


def _matches(pattern: str) -> Callable[[Result], bool]:
    rx = re.compile(pattern, re.IGNORECASE)
    return lambda r: r.returncode == 0 and bool(rx.search(r.stdout))


def _defaults_true(r: Result) -> bool:
    return r.returncode == 0 and r.stdout.strip() == "1"


def _defaults_false(r: Result) -> bool:
    return r.returncode == 0 and r.stdout.strip() == "0"


def _absent(r: Result) -> bool:
    """`defaults read` exits non-zero when the key does not exist (macOS 27 reworded the message)."""
    return r.returncode != 0 and ("does not exist" in r.stdout or "Could not find key" in r.stdout)


def parse_key_values(text: str) -> dict[str, str]:
    """Parse `key value ...` lines (pmset -g, sshd -G) into a dict of first values.

    Case-sensitive on purpose: pmset prints its settings in lower case, and headings such as
    "Sleep On Power Button 1" must not be mistaken for the `sleep` setting.
    """
    out: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            out.setdefault(parts[0], parts[1])
    return out


def _sshd_settings(r: Result) -> bool:
    # sshd keywords are case-insensitive: older versions print them in lower case, 10.x does not.
    lowered = "\n".join(k.lower() + " " + v for k, _, v in (ln.strip().partition(" ") for ln in r.stdout.splitlines()))
    return _settings(SSHD_REQUIRED)(Result(r.returncode, lowered))


def _settings(required: dict[str, str]) -> Callable[[Result], bool]:
    def judge(r: Result) -> bool:
        if r.returncode != 0:
            return False
        actual = parse_key_values(r.stdout)
        return all(actual.get(k) == v for k, v in required.items())

    return judge


def _owner_mode(owner: str, mode: str) -> Callable[[Result], bool]:
    return lambda r: r.returncode == 0 and r.stdout.split() == [owner, mode]


def _is_private_address(host: str) -> bool:
    host = host.strip("[]").split("%")[0]
    if host in {"*", ""}:
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost"
    if addr.is_loopback:
        return True
    net = TAILNET_V4 if addr.version == 4 else TAILNET_V6
    return addr in net


def parse_listeners(lsof_output: str) -> list[tuple[str, str, str]]:
    """Return (command, host, port) for each listening socket in `lsof -nP -iTCP -sTCP:LISTEN`."""
    found = []
    for line in lsof_output.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 9 or "(LISTEN)" not in line:
            continue
        name = parts[-2] if parts[-1] == "(LISTEN)" else parts[-1]
        host, _, port = name.rpartition(":")
        found.append((parts[0], host, port))
    return found


def unexpected_listeners(lsof_output: str) -> list[str]:
    bad = []
    for command, host, port in parse_listeners(lsof_output):
        if _is_private_address(host):
            continue
        allowed = ALLOWED_LISTENERS.get(command, set())
        if "*" not in allowed and port not in allowed:
            bad.append(f"{command} on {host}:{port}")
    return sorted(set(bad))


def _no_unexpected_listeners(r: Result) -> bool:
    # tailscaled always listens, so a healthy answer is never empty: no header, no pass.
    return r.returncode == 0 and r.stdout.startswith("COMMAND") and not unexpected_listeners(r.stdout)


# --- the checks ------------------------------------------------------------------------


def checks() -> list[Check]:
    su = "/Library/Preferences/com.apple.SoftwareUpdate"
    lw = "/Library/Preferences/com.apple.loginwindow"
    out = [
        Check("FileVault is on", ("fdesetup", "status"), _contains("FileVault is On"),
              "System Settings > Privacy & Security > FileVault"),
        Check("System Integrity Protection is on", ("csrutil", "status"),
              _matches(r"status:\s*enabled"), "Boot to Recovery and run: csrutil enable"),
        Check("Gatekeeper is on", ("spctl", "--status"), _contains("assessments enabled"),
              "sudo spctl --global-enable"),
        Check("Firewall is on", (FIREWALL, "--getglobalstate"), _matches(r"enabled|state = [12]"),
              "re-run the playbook (hardening role)"),
        Check("Firewall stealth mode is on", (FIREWALL, "--getstealthmode"),
              _matches(r"stealth mode (is )?(on|enabled)"), "re-run the playbook (hardening role)"),
        Check("Guest account is off", ("defaults", "read", lw, "GuestEnabled"), _defaults_false,
              "re-run the playbook (hardening role)"),
        Check("Automatic login is off", ("defaults", "read", lw, "autoLoginUser"), _absent,
              "System Settings > Users & Groups > Automatically log in as: Off"),
        Check("Never sleeps and restarts after a power cut", ("pmset", "-g", "custom"),
              _settings(PMSET_REQUIRED), "re-run the playbook (hardening role)"),
        # -G, not -T: -T needs host keys, and macOS only makes them once Remote Login is used.
        Check("SSH is key-only, no root, no forwarding", ("sshd", "-G"), _sshd_settings,
              "re-run the playbook; check /etc/ssh/sshd_config.d/100-platform.conf"),
        Check("Nothing unexpected listens on the network",
              ("lsof", "-nP", "-iTCP", "-sTCP:LISTEN"), _no_unexpected_listeners,
              "find the process in the output and remove it, or record why it is allowed",
              saw=lambda out: ", ".join(unexpected_listeners(out)) or out),
        Check("Platform user exists", ("id", "-u", PLATFORM_USER), lambda r: r.returncode == 0 and r.stdout.strip().isdigit(),
              "re-run the playbook (platform_user role)"),
        Check("Platform user is not an administrator",
              ("dseditgroup", "-o", "checkmember", "-m", PLATFORM_USER, "admin"),
              # Not a member exits 1, or 67 since macOS 27. The words matter, not the number.
              lambda r: r.returncode != 0 and "is NOT a member" in r.stdout,
              f"sudo dseditgroup -o edit -d {PLATFORM_USER} -t user admin"),
        Check("Platform user is hidden", ("dscl", ".", "-read", PLATFORM_HOME, "IsHidden"),
              _matches(r"IsHidden:\s*1"), "re-run the playbook (platform_user role)"),
        Check("Platform home is private", ("stat", "-f", "%Su %Lp", PLATFORM_HOME),
              _owner_mode(PLATFORM_USER, "700"), f"sudo chmod 700 {PLATFORM_HOME}"),
    ]
    out += [
        Check(f"Automatic updates: {key}", ("defaults", "read", su, key), _defaults_true,
              "re-run the playbook (hardening role)")
        for key in SOFTWAREUPDATE_REQUIRED
    ]
    out += [
        Check(f"Data directory {d} is private", ("stat", "-f", "%Su %Lp", f"{PLATFORM_HOME}/data/{d}"),
              _owner_mode(PLATFORM_USER, "700"), "re-run the playbook (platform_user role)")
        for d in DATA_DIRS
    ]
    out += [
        Check(f"Service {svc} is loaded", ("launchctl", "print", f"system/{LAUNCHD_PREFIX}.{svc}"),
              _matches(r"state = "), "re-run the playbook")
        for svc in ("colima", "attest", "node-exporter", "heartbeat", "vllm")
    ]
    return out


def attest(runner: Runner = run_command, selected: Sequence[Check] | None = None) -> list[Outcome]:
    outcomes = []
    for check in selected if selected is not None else checks():
        result = runner(check.cmd)
        try:
            passed = bool(check.passes(result))
        except Exception:  # noqa: BLE001 - an unparseable answer is a failure (fail closed)
            passed = False
        output = result.stdout.strip()
        if check.saw and not passed:
            output = check.saw(output)
        outcomes.append(Outcome(check.name, passed, check.hint, output))
    return outcomes


def attest_until_settled(retry_for: float, runner: Runner = run_command, *, every: float = 15,
                         clock: Callable[[], float] = time.monotonic,
                         sleep: Callable[[float], None] = time.sleep) -> list[Outcome]:
    """Run every check again until all pass or `retry_for` seconds are up.

    At boot this job starts beside the services it checks, so a first look can fail only
    because the Mac is still starting. Real drift still fails, a few minutes later.
    """
    deadline = clock() + retry_for
    while True:
        outcomes = attest(runner)
        if all(o.passed for o in outcomes) or clock() + every > deadline:
            return outcomes
        sleep(every)


def report(outcomes: Sequence[Outcome]) -> str:
    lines = []
    for o in outcomes:
        lines.append(f"{'PASS' if o.passed else 'FAIL'}  {o.name}")
        if not o.passed:
            lines.append(f"      fix: {o.hint}")
            if o.output:
                lines.append("      saw: " + o.output.splitlines()[0][:200])
    failures = sum(not o.passed for o in outcomes)
    lines.append("")
    lines.append("All checks passed." if not failures else f"{failures} check(s) failed.")
    return "\n".join(lines)


def share_with_platform_group(path: str) -> None:
    """Let the heartbeat (platform user) read the results: root:agent-platform, mode 0640.

    If the group is missing the file stays 0600, the heartbeat cannot read it, and it
    reports attest_passed=false: fail closed.
    """
    os.chmod(path, 0o600)
    try:
        gid = grp.getgrnam(PLATFORM_GROUP).gr_gid
    except KeyError:
        return
    os.chown(path, 0, gid)
    os.chmod(path, 0o640)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", metavar="PATH", help="also write the results as JSON")
    parser.add_argument("--retry-for", type=float, default=0, metavar="SECONDS",
                        help="keep checking this long before reporting a failure")
    args = parser.parse_args(argv)

    if sys.platform != "darwin":
        print("attestation runs on the Mac mini only", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("run as root (sudo): several checks read root-only state", file=sys.stderr)
        return 2

    outcomes = attest_until_settled(args.retry_for)
    print(report(outcomes))
    if args.json:
        payload = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "passed": all(o.passed for o in outcomes),
            "checks": [{"name": o.name, "passed": o.passed} for o in outcomes],
        }
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        share_with_platform_group(args.json)
    return min(sum(not o.passed for o in outcomes), 125)


if __name__ == "__main__":
    sys.exit(main())
