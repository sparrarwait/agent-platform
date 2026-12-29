"""The watchman's nightly check of its own settings (B310), with stand-ins for what it asks."""

from __future__ import annotations

import ipaddress

from agent_platform.host import watchman_check as w

# `iptables -S INPUT` on the watchman: Oracle's rules without SSH, under Tailscale's jump.
FIREWALL = """-P INPUT ACCEPT
-A INPUT -j ts-input
-A INPUT -m state --state RELATED,ESTABLISHED -j ACCEPT
-A INPUT -p icmp -j ACCEPT
-A INPUT -i lo -j ACCEPT
-A INPUT -j REJECT --reject-with icmp-host-prohibited
"""
TAILNET_IP = ipaddress.ip_address(0x64400001)
SS = f"""LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:* users:(("systemd-resolve",pid=1,fd=1))
LISTEN 0 4096 {TAILNET_IP}:3128 0.0.0.0:* users:(("squid",pid=2,fd=2))
LISTEN 0 4096 [fd7a:115c:a1e0::1]:443 [::]:* users:(("x",pid=3,fd=3))
LISTEN 0 4096 0.0.0.0:41641 0.0.0.0:* users:(("tailscaled",pid=4,fd=4))
"""


def healthy(changes: dict[str, tuple[int, str]] | None = None):
    answers = {
        "systemctl is-active ssh.service": (3, "inactive\n"), "systemctl is-active ssh.socket": (3, "inactive\n"),
        "dpkg-query -W -f=${Status} openssh-server": (1, "no packages found matching openssh-server\n"),
        "iptables -S INPUT": (0, FIREWALL), "ss -H -tlnp": (0, SS),
        "apt-config dump": (0, 'APT::Periodic::Unattended-Upgrade "1";\nUnattended-Upgrade::Automatic-Reboot "true";\n'),
    } | (changes or {})
    return lambda cmd: answers.get(" ".join(cmd), (0, "active\n"))


def failed(changes):
    return [name for name, ok in w.checks(healthy(changes)).items() if not ok]


def test_a_watchman_as_built_passes():
    assert failed({}) == []


def test_each_kind_of_drift_is_named():
    assert failed({"systemctl is-active ssh.socket": (0, "active\n")}) == ["SSH is off"]
    assert failed({"dpkg-query -W -f=${Status} openssh-server": (0, "install ok installed")}) == ["SSH is off"]
    ssh = "-A INPUT -p tcp -m state --state NEW -m tcp --dport 22 -j ACCEPT\n"
    last = "-A INPUT -j REJECT"
    for rules in (FIREWALL.replace(last, ssh + last), FIREWALL.split(last)[0], "-P INPUT ACCEPT\n", ""):
        assert failed({"iptables -S INPUT": (0, rules)}) == ["Firewall lets in only the tailnet"]
    for listener in ("0.0.0.0:111", "*:80", "10.20.1.5:3128"):
        line = f'LISTEN 0 1 {listener} 0.0.0.0:* users:(("thing",pid=9,fd=9))\n'
        assert failed({"ss -H -tlnp": (0, SS + line)}) == ["Nothing listens outside the tailnet"]
    assert failed({"systemctl is-active squid": (3, "failed\n")}) == ["Services are running"]
    assert failed({f"sha256sum --check --quiet --strict {w.BASELINE}": (1, "FAILED")}) == ["Files are as built"]
    assert failed({"apt-config dump": (0, "")}) == ["Updates install themselves", "Restarts itself for updates"]


def test_a_command_that_cannot_answer_is_a_failure():
    assert set(w.checks(lambda cmd: (127, "FileNotFoundError")).values()) == {False}


def test_the_answers_are_written_for_the_node_exporter(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "checks", lambda notes: notes.append("firewall: a rule") or {"SSH is off": False})
    out = tmp_path / "w.prom"
    w.main(str(out))
    assert 'platform_watchman_check_failed{check="SSH is off"} 1' in out.read_text()
    assert "# firewall: a rule" in out.read_text()
    assert out.stat().st_mode & 0o777 == 0o644
