"""The Mac attestation suite judges correctly, using recorded command outputs.

A hardened Mac must pass every check; each kind of drift must be reported; and anything
unexpected (a missing command, garbled output) must fail closed. This is increment 1's
"done when": a deliberate drift such as the firewall being off is reported.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from agent_platform.host import attest
from agent_platform.host.attest import Result

# A tailnet address, built rather than written so the hygiene test's IP scan stays strict.
TAILNET_IP = str(attest.TAILNET_V4[1234])

LSOF_HARDENED = f"""\
COMMAND     PID     USER   FD   TYPE             DEVICE SIZE/OFF NODE NAME
rapportd    512    admin    8u  IPv4 0x3333333333333333      0t0  TCP *:49152 (LISTEN)
com.docke   900 platform    9u  IPv4 0x4444444444444444      0t0  TCP 127.0.0.1:2375 (LISTEN)
vllm        950 platform   10u  IPv6 0x5555555555555555      0t0  TCP [::1]:8000 (LISTEN)
tailscale   600     root   11u  IPv4 0x6666666666666666      0t0  TCP {TAILNET_IP}:41641 (LISTEN)
"""

PMSET_HARDENED = """\
AC Power:
 Sleep On Power Button 1
 autorestart          1
 powernap             0
 disksleep            0
 sleep                0
 displaysleep         10
 womp                 1
"""

SSHD_HARDENED = """\
port 22
permitrootlogin no
passwordauthentication no
kbdinteractiveauthentication no
x11forwarding no
allowtcpforwarding no
"""

def _hardened_answer(cmd: Sequence[str]) -> Result:
    joined = " ".join(cmd)
    table = {
        "fdesetup status": Result(0, "FileVault is On."),
        "csrutil status": Result(0, "System Integrity Protection status: enabled."),
        "spctl --status": Result(0, "assessments enabled"),
        "--getglobalstate": Result(0, "Firewall is enabled. (State = 1)"),
        "--getstealthmode": Result(0, "Firewall stealth mode is on"),
        "GuestEnabled": Result(0, "0"),
        "autoLoginUser": Result(1, "The domain/default pair of (loginwindow, autoLoginUser) does not exist"),
        "pmset -g custom": Result(0, PMSET_HARDENED),
        "sshd -G": Result(0, SSHD_HARDENED),
        "lsof": Result(0, LSOF_HARDENED),
        "id -u platform": Result(0, "502"),
        "checkmember": Result(1, "no platform is NOT a member of admin"),
        "IsHidden": Result(0, "dsAttrTypeNative:IsHidden: 1"),
        "stat": Result(0, "platform 700"),
        "SoftwareUpdate": Result(0, "1"),
        "launchctl print": Result(0, "system/dev.agent-platform.x = { state = running }"),
    }
    for needle, result in table.items():
        if needle in joined:
            return result
    raise AssertionError(f"no recorded output for: {joined}")


def runner_with(**overrides: Result):
    """A runner that answers like a hardened Mac, except where a needle in the command matches."""

    def run(cmd: Sequence[str]) -> Result:
        joined = " ".join(cmd)
        for needle, result in overrides.items():
            if needle.replace("_", " ") in joined or needle in joined:
                return result
        return _hardened_answer(cmd)

    return run


def failed(outcomes) -> set[str]:
    return {o.name for o in outcomes if not o.passed}


def test_hardened_mac_passes_every_check():
    outcomes = attest.attest(runner_with())
    assert outcomes, "no checks defined"
    assert failed(outcomes) == set(), attest.report(outcomes)


@pytest.mark.parametrize(
    ("needle", "drifted", "expected_failure"),
    [
        ("--getglobalstate", Result(0, "Firewall is disabled. (State = 0)"), "Firewall is on"),
        ("--getstealthmode", Result(0, "Firewall stealth mode is off"), "Firewall stealth mode is on"),
        ("fdesetup", Result(0, "FileVault is Off."), "FileVault is on"),
        ("csrutil", Result(0, "System Integrity Protection status: disabled."),
         "System Integrity Protection is on"),
        ("spctl", Result(0, "assessments disabled"), "Gatekeeper is on"),
        ("GuestEnabled", Result(0, "1"), "Guest account is off"),
        ("autoLoginUser", Result(0, "admin"), "Automatic login is off"),
        ("pmset", Result(0, PMSET_HARDENED.replace("sleep                0", "sleep                1")),
         "Never sleeps and restarts after a power cut"),
        ("sshd", Result(0, SSHD_HARDENED.replace("passwordauthentication no", "passwordauthentication yes")),
         "SSH is key-only, no root, no forwarding"),
        ("checkmember", Result(0, "yes platform is a member of admin"),
         "Platform user is not an administrator"),
        ("stat", Result(0, "platform 755"), "Platform home is private"),
        ("CriticalUpdateInstall", Result(0, "0"), "Automatic updates: CriticalUpdateInstall"),
        ("dev.agent-platform.colima", Result(113, "Could not find service"), "Service colima is loaded"),
    ],
)
def test_drift_is_reported(needle, drifted, expected_failure):
    outcomes = attest.attest(runner_with(**{needle: drifted}))
    assert expected_failure in failed(outcomes)


def test_a_new_listener_on_the_network_is_drift():
    lsof = LSOF_HARDENED + (
        "python3    1200 platform   12u  IPv4 0x7777777777777777      0t0  TCP *:8000 (LISTEN)\n"
        "ControlCe   300    admin   13u  IPv4 0x8888888888888888      0t0  TCP 192.168.1.20:7000 (LISTEN)\n"
    )
    assert attest.unexpected_listeners(lsof) == [
        "ControlCe on 192.168.1.20:7000",
        "python3 on *:8000",
    ]
    outcomes = attest.attest(runner_with(lsof=Result(0, lsof)))
    assert "Nothing unexpected listens on the network" in failed(outcomes)


def test_loopback_and_tailnet_listeners_are_allowed():
    assert attest.unexpected_listeners(LSOF_HARDENED) == []


def test_remote_login_or_screen_sharing_listening_is_drift():
    lsof = LSOF_HARDENED + (
        "launchd       1     root   22u  IPv6 0x1      0t0  TCP *:22 (LISTEN)\n"
        "launchd       1     root   24u  IPv4 0x9      0t0  TCP *:5900 (LISTEN)\n"
    )
    assert attest.unexpected_listeners(lsof) == ["launchd on *:22", "launchd on *:5900"]


# What macOS 27 and OpenSSH 10.6 print, recorded on the Mac on setup day (22 Dec 2026).
MACOS_27 = {
    "autoLoginUser": Result(
        1, "Error: Could not find key 'autoLoginUser' in domain 'com.apple.loginwindow'."),
    "sshd": Result(0, "Port 22\nPermitRootLogin no\nPasswordAuthentication no\n"
                      "KbdInteractiveAuthentication no\nX11Forwarding no\nAllowTcpForwarding no\n"),
    "checkmember": Result(67, "no platform is NOT a member of admin"),
}


def test_macos_27_wording_passes():
    outcomes = attest.attest(runner_with(**MACOS_27))
    assert failed(outcomes) == set(), attest.report(outcomes)


@pytest.mark.parametrize(
    ("needle", "drifted", "expected_failure"),
    [
        ("autoLoginUser", Result(1, "Error: Could not find domain."), "Automatic login is off"),
        ("sshd", Result(0, MACOS_27["sshd"].stdout.replace("PermitRootLogin no", "PermitRootLogin yes")),
         "SSH is key-only, no root, no forwarding"),
        ("checkmember", Result(67, "Unable to find the user record"), "Platform user is not an administrator"),
    ],
)
def test_macos_27_drift_is_still_reported(needle, drifted, expected_failure):
    outcomes = attest.attest(runner_with(**{**MACOS_27, needle: drifted}))
    assert failed(outcomes) == {expected_failure}


def test_report_names_the_unexpected_listener():
    lsof = LSOF_HARDENED + "limactl   13735 platform   12u  IPv6 0x1      0t0  TCP *:53 (LISTEN)\n"
    assert "saw: limactl on *:53" in attest.report(attest.attest(runner_with(lsof=Result(0, lsof))))


@pytest.mark.parametrize(
    "broken",
    [
        Result(127, "FileNotFoundError: no such command"),
        Result(1, ""),
        Result(0, ""),
        Result(0, "garbled \x00 output"),
    ],
)
def test_every_check_fails_closed(broken):
    outcomes = attest.attest(lambda _cmd: broken)
    passed = {o.name for o in outcomes if o.passed}
    assert passed == set(), f"these passed on a broken answer: {sorted(passed)}"


def test_a_judge_that_raises_counts_as_failure():
    boom = attest.Check("explodes", ("true",), lambda r: 1 / 0, "n/a")
    [outcome] = attest.attest(lambda _cmd: Result(0, "x"), [boom])
    assert outcome.passed is False


def test_services_still_starting_at_boot_get_time_to_settle():
    now, looks = [0.0], []

    def starting(cmd):
        if "--getglobalstate" in cmd:
            looks.append(now[0])
            if len(looks) < 3:
                return Result(1, "still starting")
        return runner_with()(cmd)

    def sleep(seconds):
        now[0] += seconds

    outcomes = attest.attest_until_settled(300, starting, clock=lambda: now[0], sleep=sleep)
    assert all(o.passed for o in outcomes)
    assert looks == [0, 15, 30]


def test_real_drift_still_fails_once_the_time_is_up():
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    drifted = runner_with(**{"--getglobalstate": Result(0, "Firewall is disabled.")})
    outcomes = attest.attest_until_settled(300, drifted, clock=lambda: now[0], sleep=sleep)
    assert [o.name for o in outcomes if not o.passed] == ["Firewall is on"]
    assert now[0] == 300


def test_report_names_failures_and_how_to_fix_them():
    outcomes = attest.attest(runner_with(**{"--getglobalstate": Result(0, "Firewall is disabled.")}))
    text = attest.report(outcomes)
    assert "FAIL  Firewall is on" in text
    assert "fix:" in text
    assert text.endswith("1 check(s) failed.")


def test_main_refuses_to_run_off_the_mac(monkeypatch, capsys):
    monkeypatch.setattr(attest.sys, "platform", "linux")
    assert attest.main([]) == 2
    assert "Mac mini only" in capsys.readouterr().err


def test_parse_key_values_takes_first_value():
    assert attest.parse_key_values(" sleep  0 (sleep prevented by x)\nfoo\n") == {"sleep": "0"}


def test_results_file_is_never_world_readable(tmp_path, monkeypatch):
    path = tmp_path / "attest.json"
    path.write_text("{}")
    path.chmod(0o666)
    monkeypatch.setattr(attest.grp, "getgrnam", lambda name: (_ for _ in ()).throw(KeyError(name)))
    attest.share_with_platform_group(str(path))
    assert path.stat().st_mode & 0o077 == 0, "without the group, only root may read it"


def test_results_file_is_shared_with_the_platform_group_only(tmp_path, monkeypatch):
    from types import SimpleNamespace

    path = tmp_path / "attest.json"
    path.write_text("{}")
    calls = []
    monkeypatch.setattr(attest.grp, "getgrnam", lambda name: SimpleNamespace(gr_gid=4242))
    monkeypatch.setattr(attest.os, "chown", lambda p, uid, gid: calls.append((uid, gid)))
    attest.share_with_platform_group(str(path))
    assert calls == [(0, 4242)]
    assert path.stat().st_mode & 0o777 == 0o640
