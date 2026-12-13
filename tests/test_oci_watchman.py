"""Static checks on the watchman: free-tier size, no public exposure, and proxies
that only reach their own hostnames (decisions B32, B38)."""

from __future__ import annotations

import re
from pathlib import Path

from test_oci_network import blocks, tf_text

WATCHMAN = Path(__file__).resolve().parent.parent / "infra" / "oci" / "watchman"


def domains(name: str) -> list[str]:
    lines = (WATCHMAN / name).read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def test_arm_instances_fit_the_always_free_allowance():
    ocpus = memory = 0.0
    for body in blocks("oci_core_instance", tf_text()):
        if "VM.Standard.A1.Flex" in body:
            ocpus += float(re.search(r"ocpus\s*=\s*([\d.]+)", body).group(1))
            memory += float(re.search(r"memory_in_gbs\s*=\s*([\d.]+)", body).group(1))
    assert ocpus <= 2 and memory <= 12, f"A1 total {ocpus} OCPU / {memory} GB exceeds 2 / 12"


def test_instances_have_no_public_ip_and_modern_metadata_service():
    for body in blocks("oci_core_instance", tf_text()):
        assert re.search(r"assign_public_ip\s*=\s*false", body)
        assert re.search(r"are_legacy_imds_endpoints_disabled\s*=\s*true", body)


def test_broker_proxy_reaches_only_trading212():
    hosts = domains("broker-domains.txt")
    assert hosts, "broker allow-list is empty"
    assert hosts == ["demo.trading212.com"], "the live host waits for the live-tier decision (B61)"


def test_reporting_proxy_reaches_only_this_database():
    # Not a wildcard for every Autonomous Database in London: the exact APEX host of the
    # platform's own database, taken from OpenTofu, and HTTPS only (B111 ended SQL*Net).
    assert not (WATCHMAN / "reporting-domains.txt").exists()
    assert re.search(
        r'reporting_domains\s*=\s*"\$\{split\("/", oci_database_autonomous_database\.reporting\.connection_urls\[0\]\.apex_url\)\[2\]\}\\n"',
        tf_text(),
    )
    conf = (WATCHMAN / "squid.conf").read_text()
    assert "1522" not in conf
    assert [l for l in conf.splitlines() if l.startswith("http_access allow port_reporting")] == [
        "http_access allow port_reporting reporting_hosts https_port"
    ]


def test_squid_listens_only_on_the_tailnet_and_denies_by_default():
    conf = (WATCHMAN / "squid.conf").read_text()
    ports = re.findall(r"^http_port\s+(\S+)", conf, re.MULTILINE)
    assert ports and all(p.startswith("TAILNET_IP:") for p in ports), ports
    rules = re.findall(r"^http_access\s+(.+)$", conf, re.MULTILINE)
    assert rules[-1].strip() == "deny all", "the last rule must deny everything else"
    assert "deny !CONNECT" in rules[0], "plain HTTP must be refused first"


def test_each_port_is_tied_to_its_own_list():
    conf = (WATCHMAN / "squid.conf").read_text()
    for line in re.findall(r"^http_access allow (.+)$", conf, re.MULTILINE):
        if "port_broker" in line:
            assert "broker_hosts" in line and "reporting_hosts" not in line
        elif "port_reporting" in line:
            assert "reporting_hosts" in line and "broker_hosts" not in line
        else:
            raise AssertionError(f"allow rule not tied to a port: {line}")


def render_cloud_init() -> dict:
    import yaml

    files = {
        "squid_conf": "squid.conf",
        "broker_domains": "broker-domains.txt",
        "oci_cli_requirements": "oci-cli.txt",
        "ts_proxy_bind_script": "bind-to-tailnet.sh",
        "heartbeat_py": "../../../src/agent_platform/heartbeat.py",
        "heartbeat_unit": "heartbeat.service",
        "heartbeat_secrets_unit": "heartbeat-secrets.service",
        "fetch_telegram_script": "fetch-telegram-secret.sh",
    }

    def indent(match: re.Match) -> str:
        width, name = int(match.group(1)), match.group(2)
        if name == "reporting_domains":  # rendered from the database's APEX URL by OpenTofu
            return "abc-platformrpt.adb.uk-london-1.oraclecloudapps.com"
        lines = (WATCHMAN / files[name]).read_text().split("\n")
        return lines[0] + "".join("\n" + (" " * width + l if l else l) for l in lines[1:])

    text = (WATCHMAN / "cloud-init.yaml.tftpl").read_text()
    text = re.sub(r"\$\{indent\((\d+), (\w+)\)\}", indent, text)
    text = re.sub(r"\$\{\w+\}", "placeholder", text)
    return yaml.safe_load(text)


def test_cloud_init_renders_to_valid_yaml():
    doc = render_cloud_init()
    assert doc["runcmd"], "cloud-init has no commands"
    contents = {f["path"]: f["content"] for f in doc["write_files"]}
    assert "http_access deny all" in contents["/etc/squid/squid.conf.tmpl"]
    assert any("advertise-tags=tag:watchman" in str(c) for c in doc["runcmd"])
    assert "def main()" in contents["/opt/heartbeat/heartbeat.py"]
    assert "DynamicUser=yes" in contents["/etc/systemd/system/heartbeat.service"]


def test_watchman_installs_python_packages_from_hashes_only():
    # The watchman reads Vault with these packages, as root, at first boot (review M4).
    pips = [c for c in render_cloud_init()["runcmd"] if "pip install" in str(c)]
    assert all(isinstance(c, str) for c in pips), "a ': ' in the command turned it into a YAML mapping"
    assert pips, "expected the OCI CLI install"
    for cmd in pips:
        assert "--require-hashes" in cmd and "--no-deps" in cmd and "--only-binary=:all:" in cmd, cmd
        assert "-r /opt/oci-cli-requirements.txt" in cmd, cmd
    pins = [l for l in (WATCHMAN / "oci-cli.txt").read_text().splitlines() if l and not l.startswith("#")]
    assert any(l.startswith("oci-cli==") for l in pins)
    for line in pins:
        assert re.fullmatch(r"[a-z0-9._-]+==[^ ]+ --hash=sha256:[0-9a-f]{64}", line), line


def test_cloud_init_fits_oci_user_data_limit():
    import base64

    import yaml

    rendered = "#cloud-config\n" + yaml.safe_dump(render_cloud_init())
    assert len(base64.b64encode(rendered.encode())) < 32_000, "OCI user_data is limited to 32 KB"


def test_auth_key_fetch_retries_before_tailscale_up():
    # A new Vault policy can take minutes to reach the instance; one failed read at first
    # boot must not leave the watchman off the tailnet until it is rebuilt.
    import subprocess

    runcmd = [str(c) for c in render_cloud_init()["runcmd"]]
    fetch = next(i for i, c in enumerate(runcmd) if "get-secret-bundle-by-name" in c)
    up = next(i for i, c in enumerate(runcmd) if c.startswith("tailscale up"))
    assert fetch < up
    command = runcmd[fetch]
    assert "for try in $(seq 1 20)" in command and "sleep 30" in command and "break" in command
    assert "jq -er" in command, "a missing secret must fail jq, not write 'null' as the key"
    subprocess.run(["sh", "-n", "-c", command], check=True)


def test_watchman_has_no_ssh_and_uses_run_command():
    body = blocks("oci_core_instance", tf_text())[0]
    assert "ssh_authorized_keys" not in body, "no SSH keys on the watchman (B58)"
    assert "Compute Instance Run Command" in body
    cloud_init = (WATCHMAN / "cloud-init.yaml.tftpl").read_text()
    assert "systemctl disable --now ssh.service ssh.socket" in cloud_init
    policy = "\n".join(blocks("oci_identity_policy", tf_text()))
    assert "instance-agent-command-execution-family" in policy
    assert "request.instance.id = target.instance.id" in policy, "each instance runs only its own commands"
