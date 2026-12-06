"""Static checks on the monitoring stack (B8, B40, B42)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
MON = ROOT / "mac" / "monitoring"
COMPOSE = yaml.safe_load((MON / "compose.yaml").read_text())
SERVICES = COMPOSE["services"]
VARS = yaml.safe_load((ROOT / "mac" / "ansible" / "group_vars" / "all.yml").read_text())
DIGEST_PIN = re.compile(r"^[a-z0-9./-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")


@pytest.mark.parametrize("name", SERVICES)
def test_images_are_pinned_by_digest(name):
    assert DIGEST_PIN.match(SERVICES[name]["image"]), f"{name}: pin as image:tag@sha256:<digest>"


@pytest.mark.parametrize("name", SERVICES)
def test_ports_are_published_on_loopback_only(name):
    for port in SERVICES[name].get("ports", []):
        assert str(port).startswith("127.0.0.1:"), f"{name}: publish on 127.0.0.1 only, got {port}"


@pytest.mark.parametrize("name", SERVICES)
def test_containers_are_locked_down(name):
    svc = SERVICES[name]
    assert not svc.get("privileged"), name
    assert svc.get("network_mode") != "host", name
    assert svc.get("cap_drop") == ["ALL"], f"{name}: drop all capabilities"
    assert "no-new-privileges:true" in svc.get("security_opt", []), name
    assert "mem_limit" in svc, f"{name}: set a memory limit (B31)"
    for volume in svc.get("volumes", []):
        assert "docker.sock" not in volume, f"{name}: never mount the Docker socket"


@pytest.mark.parametrize("name", SERVICES)
def test_host_mounts_are_read_only(name):
    for volume in SERVICES[name].get("volumes", []):
        source = volume.split(":")[0]
        if source.startswith(("/", "./")):
            assert volume.endswith(":ro"), f"{name}: mount {source} read-only"


def test_stack_fits_inside_the_colima_budget():
    def gb(value: str) -> float:
        number, unit = float(value[:-1]), value[-1].lower()
        return number / 1024 if unit == "m" else number

    total = sum(gb(s["mem_limit"]) for s in SERVICES.values())
    assert total <= VARS["colima_memory_gb"] / 2, f"monitoring uses {total} GB; leave half the VM for agents"


def test_grafana_has_no_default_or_anonymous_login():
    env = SERVICES["grafana"]["environment"]
    assert "GF_SECURITY_ADMIN_PASSWORD" not in env, "use the __FILE variant with a generated secret"
    assert env["GF_SECURITY_ADMIN_PASSWORD__FILE"].startswith("/run/secrets/")
    assert env["GF_AUTH_ANONYMOUS_ENABLED"] == "false"
    assert env["GF_USERS_ALLOW_SIGN_UP"] == "false"


def test_grafana_secret_is_git_ignored():
    secret = COMPOSE["secrets"]["grafana_admin_password"]["file"]
    path = (MON / secret).resolve().relative_to(ROOT)
    out = subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=ROOT, check=False)
    assert out.returncode == 0, f"{path} must be git-ignored"


def test_prometheus_scrapes_the_mac_through_the_host_gateway():
    config = yaml.safe_load((MON / "prometheus.yml").read_text())
    targets = {t for job in config["scrape_configs"] for sc in job["static_configs"] for t in sc["targets"]}
    assert "host.docker.internal:9100" in targets
    assert "host.docker.internal:host-gateway" in SERVICES["prometheus"]["extra_hosts"]


def test_retention_is_bounded():
    assert any("retention.size" in a for a in SERVICES["prometheus"]["command"])
    loki = yaml.safe_load((MON / "loki.yaml").read_text())
    assert loki["limits_config"]["retention_period"] == "720h"
    assert loki["compactor"]["retention_enabled"] is True


def test_telemetry_to_vendors_is_off():
    env = SERVICES["grafana"]["environment"]
    assert env["GF_ANALYTICS_REPORTING_ENABLED"] == "false"
    assert yaml.safe_load((MON / "loki.yaml").read_text())["analytics"]["reporting_enabled"] is False
