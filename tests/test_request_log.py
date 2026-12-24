"""Allowed and refused requests reach Loki, apart (B157, B252), tried on the real, pinned programs.

The gateway from test_open_tunnels.py, with the Mac's own Alloy and Loki behind it. The log of jobs
goes the same way, so the daily summary's questions to Loki are asked of a real one here too.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from test_open_tunnels import BROKER, SITE, Gateway, docker

from agent_platform.agents.appliance import ApplianceError
from agent_platform.host import runs, telemetry_day

MONITORING = Path(__file__).resolve().parent.parent / "mac" / "monitoring"
SERVICES = yaml.safe_load((MONITORING / "compose.yaml").read_text())["services"]


class Logged(Gateway):
    def start(self) -> None:
        # Its own network first: Envoy has to be told Alloy's address when it starts.
        docker("network", "create", f"{self.id}-logs")
        logs = self.folder / "log"
        logs.mkdir(mode=0o755)
        (logs / "jobs.log").touch(mode=0o644)
        for name, args in (
            ("loki", ["-p", "127.0.0.1::3100", "-v", f"{MONITORING}/loki.yaml:/etc/loki/loki.yaml:ro"]),
            ("alloy", ["-v", f"{MONITORING}/config.alloy:/etc/alloy/config.alloy:ro", "-v", f"{logs}:/host/log:ro",
                       "--tmpfs", "/alloy-state"]),
        ):
            docker("run", "-d", "--name", f"{self.id}-{name}", "--network", f"{self.id}-logs", "--network-alias", name,
                   *args, SERVICES[name]["image"], *SERVICES[name]["command"])
        self.monitoring = docker("inspect", f"{self.id}-alloy", "--format",
                                 "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}")
        self.loki = int(docker("port", f"{self.id}-loki", "3100").splitlines()[0].rsplit(":", 1)[1])
        self.jobs = logs / "jobs.log"
        for _ in range(120):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.loki}/ready", timeout=2)  # noqa: S310
                break
            except (OSError, urllib.error.URLError):
                time.sleep(0.5)
        super().start()

    def run(self, name: str, *args: str, image: str, command: list[str]) -> None:
        if name != "envoy":
            super().run(name, *args, image=image, command=command)
            return
        docker("create", "--name", f"{self.id}-envoy", "--network", self.id, "--network-alias", name, *args, image, *command)
        docker("network", "connect", f"{self.id}-logs", f"{self.id}-envoy")
        docker("start", f"{self.id}-envoy")

    def stop(self) -> None:
        super().stop()
        for name in ("alloy", "loki"):
            subprocess.run(["docker", "rm", "-f", f"{self.id}-{name}"], capture_output=True, check=False)
        subprocess.run(["docker", "network", "rm", f"{self.id}-logs"], capture_output=True, check=False)


@pytest.fixture
def gateway(tmp_path):
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, check=False).returncode:
        if os.environ.get("CI") == "true":
            pytest.fail("docker must be available in CI to follow a request into the log")
        pytest.skip("docker not available")
    gateway = Logged(tmp_path)
    try:
        gateway.start()
        yield gateway
    finally:
        gateway.stop()


def test_each_request_is_logged_once_as_allowed_or_refused(gateway):
    for _ in range(3):
        gateway.open("execution", BROKER).close()
    for host in ("example.com", BROKER):
        with pytest.raises(ApplianceError, match="HTTP 403"):
            gateway.open("news", host)
    runs.append(runs.line("backup", "mac", datetime.now(UTC), 9.0, 1.5, 48 * runs.MB, 0), gateway.jobs)

    ask = telemetry_day.asker(("127.0.0.1", gateway.loki, "/loki/api/v1/query"))
    by_run = 'sum by (job, place) (sum_over_time({filename="/host/log/jobs.log"} | json job, place="where", v="seconds" | unwrap v [1h]))'
    for _ in range(60):
        now = datetime.now(UTC)
        allowed = telemetry_day._asked(ask, now, "gateway-allowed")
        refused = telemetry_day._asked(ask, now, "gateway")
        ran = ask(by_run, now)
        if ran and len(refused) == 2 and sum(r["requests"] for r in allowed if r["agent"] == "execution") == 3:
            break
        time.sleep(1)
    assert {(r["agent"], r["host"].split(":")[0], r["requests"]) for r in refused} == {("news", "example.com", 1), ("news", BROKER, 1)}
    seen = {(r["agent"], r["host"].split(":")[0]): r["requests"] for r in allowed}
    assert seen[("execution", BROKER)] == 3 and set(seen) == {("execution", BROKER), ("news", SITE)}
    assert [value for _, value in ran] == [9.0]
    assert ran[0][0]["place"] == "mac"
