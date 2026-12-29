"""Are the watchman's settings still as they were built? (B310)

The watchman's hardening is applied at first boot and nothing puts it back. Every night, and after
every restart, this checks it and writes the answers where the node exporter reads them, so the
Mac's Prometheus collects them with everything else.

It runs on the watchman as root, from a systemd timer. Standard library only, and one file, because
cloud-init puts it there on its own.
"""

from __future__ import annotations

import ipaddress
import os
import re
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path

BASELINE = "/etc/platform-baseline.sha256"  # written at the end of the first boot
TEXTFILE = "/var/lib/prometheus/node-exporter/platform_watchman.prom"
SERVICES = ("squid", "heartbeat", "prometheus-node-exporter", "tailscaled")
# Tailscale's address ranges.
TAILNET = (ipaddress.ip_network((0x64400000, 10)), ipaddress.ip_network("fd7a:115c:a1e0::/48"))

Run = Callable[[Sequence[str]], "tuple[int, str]"]


def run(cmd: Sequence[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(  # noqa: S603 - the commands are constants in this file
            list(cmd), capture_output=True, text=True, timeout=60, check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"})
    except (OSError, subprocess.TimeoutExpired) as error:
        return 127, type(error).__name__
    return done.returncode, done.stdout + done.stderr


def exposed(listening: str) -> list[str]:
    """Listeners in `ss -H -tlnp` output that something outside the tailnet could reach."""
    found = []
    for line in listening.splitlines():
        parts = line.split()
        if len(parts) < 4 or '"tailscaled"' in line:  # Tailscale's own door to the tailnet
            continue
        host, _, port = parts[3].rpartition(":")
        host = host.strip("[]").split("%")[0]
        try:
            address = ipaddress.ip_address(host)
        except ValueError:  # "*" is every address
            found.append(f"{host}:{port}")
            continue
        if not (address.is_loopback or any(address in net for net in TAILNET)):
            found.append(f"{host}:{port}")
    return found


def firewall_open(rules: str) -> list[str]:
    """What `iptables -S INPUT` lets in beyond the tailnet. Empty when it is shut.

    Oracle's image loads rules that accept a few things and end by refusing the rest, and Tailscale
    puts a jump to its own chain first.
    """
    lines = [line for line in rules.splitlines() if line.startswith("-A INPUT ")]
    if not lines or not re.fullmatch(r"-A INPUT -j (REJECT( --reject-with \S+)?|DROP)", lines[-1]):
        return lines or ["no rules"]
    allowed = (r"-j ts-input", r"-i lo -j ACCEPT", r"-p icmp -j ACCEPT",
               r"-m (state --state|conntrack --ctstate) (RELATED,ESTABLISHED|ESTABLISHED,RELATED) -j ACCEPT")
    return [line for line in lines[:-1]
            if not any(re.fullmatch("-A INPUT " + rule, line) for rule in allowed)]


def checks(ask: Run = run, notes: list[str] | None = None) -> dict[str, bool]:
    """Each check by name. Anything that can't be asked, or answers oddly, has failed."""

    def yes(*cmd: str) -> str:
        code, out = ask(cmd)
        return out if code == 0 else ""

    # The SSH server is removed altogether. dpkg-query exits 1 for a package it has never had.
    code, package = ask(["dpkg-query", "-W", "-f=${Status}", "openssh-server"])
    gone = code == 1 or (code == 0 and "install ok installed" not in package)
    apt = yes("apt-config", "dump").splitlines()
    listening = yes("ss", "-H", "-tlnp")
    opened = firewall_open(yes("iptables", "-S", "INPUT"))
    if notes is not None:
        notes += [f"firewall: {line}" for line in opened]
    return {
        "SSH is off": gone and all(ask(["systemctl", "is-active", unit])[1].strip() in ("inactive", "unknown")
                                   for unit in ("ssh.service", "ssh.socket")),
        "Firewall lets in only the tailnet": not opened,
        # Tailscale always listens, so an empty answer means that the question failed.
        "Nothing listens outside the tailnet": bool(listening) and not exposed(listening),
        "Services are running": all(ask(["systemctl", "is-active", name])[0] == 0 for name in SERVICES),
        "Files are as built": ask(["sha256sum", "--check", "--quiet", "--strict", BASELINE])[0] == 0,
        "Updates install themselves": 'APT::Periodic::Unattended-Upgrade "1";' in apt
        and ask(["systemctl", "is-active", "apt-daily-upgrade.timer"])[0] == 0,
        "Restarts itself for updates": 'Unattended-Upgrade::Automatic-Reboot "true";' in apt,
    }


def render(results: dict[str, bool], now: float, notes: Sequence[str] = ()) -> str:
    lines = ["# HELP platform_watchman_check_failed A setting on the watchman is not as it was built.",
             "# TYPE platform_watchman_check_failed gauge"]
    lines += [f'platform_watchman_check_failed{{check="{name}"}} {int(not ok)}' for name, ok in results.items()]
    lines += ["# HELP platform_watchman_check_timestamp_seconds When the watchman last checked itself.",
              "# TYPE platform_watchman_check_timestamp_seconds gauge",
              f"platform_watchman_check_timestamp_seconds {now:.0f}"]
    # Comments, which the node exporter skips. Nothing else on the watchman can be read without root.
    lines += [f"# {note}" for note in notes]
    return "\n".join(lines) + "\n"


def main(textfile: str = TEXTFILE) -> None:
    notes: list[str] = []
    results = checks(notes=notes)
    for name, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    part = Path(textfile + ".tmp")
    part.write_text(render(results, time.time(), notes))
    part.chmod(0o644)  # the node exporter isn't root
    os.replace(part, textfile)


if __name__ == "__main__":
    main()
