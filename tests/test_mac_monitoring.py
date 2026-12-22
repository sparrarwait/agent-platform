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


def test_nothing_signals_containers_with_docker_kill():
    """Docker then counts them as stopped by hand, and they stay down after a power cut."""
    for tasks in (ROOT / "mac" / "ansible").rglob("tasks/*.yml"):
        code = "\n".join(line.split("#")[0] for line in tasks.read_text().splitlines())
        assert not re.search(r"docker(-compose| compose)?\s+kill", code), tasks


def test_every_service_that_ships_metrics_or_logs_is_scraped():
    jobs = {j["job_name"] for j in yaml.safe_load((MON / "prometheus.yml").read_text())["scrape_configs"]}
    assert {"prometheus", "alertmanager", "loki", "alloy"} <= jobs


def test_alloy_can_write_its_state_directory():
    """The image's own /var/lib/alloy belongs to a user the container doesn't run as."""
    svc = SERVICES["alloy"]
    assert "--storage.path=/alloy-state" in svc["command"]
    assert "alloy-state:/alloy-state" in svc["volumes"]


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


PROMETHEUS = yaml.safe_load((MON / "prometheus.yml").read_text())
JOBS = {job["job_name"]: job for job in PROMETHEUS["scrape_configs"]}
ROLES = ROOT / "mac" / "ansible" / "roles"


def test_prometheus_scrapes_the_mac_through_the_host_gateway():
    targets = {t for job in JOBS.values() for sc in job.get("static_configs", []) for t in sc["targets"]}
    assert "host.docker.internal:9100" in targets
    assert "host.docker.internal:host-gateway" in SERVICES["prometheus"]["extra_hosts"]


def _sd_file(job: str) -> str:
    [sd] = JOBS[job]["file_sd_configs"]
    [path] = sd["files"]
    assert path.startswith("/etc/prometheus/targets/")
    return Path(path).name


def _task_writing(role: str, filename: str) -> dict:
    tasks = yaml.safe_load((ROLES / role / "tasks" / "main.yml").read_text())
    [task] = [t for t in tasks if str(t.get("ansible.builtin.copy", {}).get("dest", "")).endswith(f"/targets/{filename}")]
    return task


# --- B101: the appliance and the model ----------------------------------------------------


@pytest.mark.parametrize("job, path", [
    ("envoy", "/stats/prometheus"), ("opa", "/opa/metrics"), ("litellm", "/litellm/metrics"),
])
def test_prometheus_scrapes_the_appliance_through_envoys_metrics_listener(job, path):
    from agent_platform.appliance import render

    assert JOBS[job]["metrics_path"] == path
    assert path in render.METRICS_ROUTES
    filename = _sd_file(job)
    task = _task_writing("appliance", filename)
    assert f"envoy:{render.METRICS_PORT}" in task["ansible.builtin.copy"]["content"]
    assert task["when"] == "appliance_missing | length == 0", "only once the appliance has started"


def test_prometheus_scrapes_vllm_on_the_macs_loopback():
    assert "metrics_path" not in JOBS["vllm"]  # vLLM's own /metrics
    task = _task_writing("local_models", _sd_file("vllm"))
    assert "host.docker.internal:' ~ local_model_port" in task["ansible.builtin.copy"]["content"]


def test_prometheus_reaches_envoy_only_over_the_internal_metrics_network():
    from agent_platform.appliance import render

    assert "appliance-metrics" in SERVICES["prometheus"]["networks"]
    net = COMPOSE["networks"]["appliance-metrics"]
    assert net["name"] == render.METRICS_NETWORK and net["internal"] is True
    assert net["ipam"]["config"] == [{"subnet": render.METRICS_SUBNET}]
    others = [n for n, s in SERVICES.items() if "appliance-metrics" in s.get("networks", []) and n != "prometheus"]
    assert others == [], "only Prometheus joins the appliance's metrics network"


def test_alloy_receives_opentelemetry_on_loopback_only():
    ports = SERVICES["alloy"]["ports"]
    assert sorted(ports) == ["127.0.0.1:4317:4317", "127.0.0.1:4318:4318"]
    alloy = (MON / "config.alloy").read_text()
    assert 'otelcol.receiver.otlp "agents"' in alloy
    assert "http://prometheus:9090/api/v1/otlp" in alloy
    assert "--web.enable-otlp-receiver" in SERVICES["prometheus"]["command"]


def test_node_exporter_reads_the_platforms_textfiles():
    plist = (ROLES / "monitoring" / "templates" / "node-exporter.plist.j2").read_text()
    assert "--collector.textfile.directory={{ textfile_dir }}" in plist
    for template in (ROLES / "monitoring" / "templates" / "heartbeat.plist.j2",
                     ROLES / "appliance" / "templates" / "issuer.plist.j2"):
        text = template.read_text()
        assert "<string>--textfile-dir</string>\n    <string>{{ textfile_dir }}</string>" in text, template.name


# --- B102: the Mac watches the watchman --------------------------------------------------------


def test_prometheus_scrapes_the_watchman_on_9100_over_the_tailnet():
    task = _task_writing("monitoring", _sd_file("watchman"))
    assert "watchman_tailnet_ip ~ ':9100'" in task["ansible.builtin.copy"]["content"]
    assert task["when"] == "watchman_tailnet_ip is defined"
    policy = (ROOT / "infra" / "tailscale" / "policy.hujson").read_text()
    assert "tag:watchman:9100" in policy, "the tailnet must let the Mac reach the watchman's exporter"


def test_generated_scrape_targets_are_git_ignored():
    import subprocess

    out = subprocess.run(["git", "check-ignore", "-q", "mac/monitoring/targets/watchman.json"], cwd=ROOT, check=False)
    assert out.returncode == 0


def test_retention_is_bounded():
    assert any("retention.size" in a for a in SERVICES["prometheus"]["command"])
    loki = yaml.safe_load((MON / "loki.yaml").read_text())
    assert loki["limits_config"]["retention_period"] == "720h"
    assert loki["compactor"]["retention_enabled"] is True


def test_telemetry_to_vendors_is_off():
    env = SERVICES["grafana"]["environment"]
    assert env["GF_ANALYTICS_REPORTING_ENABLED"] == "false"
    assert yaml.safe_load((MON / "loki.yaml").read_text())["analytics"]["reporting_enabled"] is False
