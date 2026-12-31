"""Static checks on the Mac configuration code (increment 1).

The playbook can only really run on the Mac, so CI checks everything that can be checked
without one: syntax, module hygiene, idempotency markers, rendered templates, and the
resource budget. The Mac itself is checked by src/agent_platform/host/attest.py.
"""

from __future__ import annotations

import ast
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

from agent_platform.backup import nightly
from agent_platform.models import compare

ROOT = Path(__file__).resolve().parent.parent
MAC = ROOT / "mac"
ANSIBLE = MAC / "ansible"
ROLES = ANSIBLE / "roles"
TASK_FILES = sorted(ROLES.glob("*/tasks/*.yml"))
VARS = yaml.safe_load((ANSIBLE / "group_vars" / "all.yml").read_text())

MODULE_KEYS_IGNORED = {
    "name", "become", "become_user", "when", "loop", "loop_control", "register", "changed_when",
    "failed_when", "no_log", "notify", "tags", "vars", "check_mode", "ignore_errors", "environment",
    "until", "retries", "delay",
}


def flat(found: list[dict]) -> list[dict]:
    """Tasks in order, with the ones inside blocks in place of the block."""
    out = []
    for task in found:
        if "block" in task:
            out += flat(task["block"] + task.get("rescue", []) + task.get("always", []))
        else:
            out.append(task)
    return out


def tasks() -> list[tuple[str, dict]]:
    out = []
    for path in TASK_FILES:
        for task in flat(yaml.safe_load(path.read_text()) or []):
            out.append((f"{path.parent.parent.name}: {task.get('name', '?')}", task))
    return out


def module_of(task: dict) -> str:
    keys = [k for k in task if k not in MODULE_KEYS_IGNORED]
    assert len(keys) == 1, f"expected exactly one module key, found {keys}"
    return keys[0]


def render(template: Path, **extra) -> str:
    # Mirror Ansible's template module: these are config files (plist, sshd), not HTML, so
    # nothing is escaped. select_autoescape still escapes .html/.xml templates if one appears.
    env = jinja2.Environment(
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
        autoescape=jinja2.select_autoescape(
            enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False
        ),
    )
    env.filters["ternary"] = lambda value, yes, no: yes if value else no
    context = {**VARS, "ansible_facts": {"user_id": "admin"}, **extra}
    # group_vars reference each other (e.g. platform_home uses platform_user); resolve them.
    for _ in range(3):
        context = {
            k: env.from_string(v).render(context) if isinstance(v, str) and "{{" in v else v
            for k, v in context.items()
        }
    return env.from_string(template.read_text()).render(context)


def test_roles_have_tasks():
    assert {p.parent.parent.name for p in TASK_FILES} >= {
        "hardening", "platform_user", "colima", "attestation", "monitoring", "common"
    }


def test_playbook_syntax():
    # Prefer the one installed next to this Python (CI's pip install, or uv's venv).
    beside = Path(sys.executable).parent / "ansible-playbook"
    playbook = str(beside) if beside.exists() else shutil.which("ansible-playbook")
    if not playbook:
        pytest.fail("ansible-playbook not found: install requirements/dev.txt")
    env = {**os.environ, "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg")}
    proc = subprocess.run(
        [playbook, "--syntax-check", "-i", "inventory.yml", "site.yml"],
        cwd=ANSIBLE, env=env, capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_only_builtin_modules_are_used():
    """B29: no Galaxy collections, so nothing is downloaded at run time."""
    bad = [f"{name}: {module_of(t)}" for name, t in tasks() if not module_of(t).startswith("ansible.builtin.")]
    assert not bad, f"use fully qualified ansible.builtin modules only: {bad}"


def test_no_shell_module():
    bad = [name for name, t in tasks() if module_of(t) in {"ansible.builtin.shell", "ansible.builtin.raw"}]
    assert not bad, f"use ansible.builtin.command (no shell interpolation): {bad}"


def test_every_command_declares_when_it_changes_something():
    """Idempotency: a command task must say whether it changed anything."""
    bad = [name for name, t in tasks() if module_of(t) == "ansible.builtin.command" and "changed_when" not in t]
    assert not bad, f"add changed_when to: {bad}"


def test_secrets_are_not_logged():
    for name, task in tasks():
        args = task.get(module_of(task))
        if isinstance(args, dict) and "password" in args:
            assert task.get("no_log") is True, f"{name}: set no_log: true"


def test_nothing_is_piped_from_the_internet_in_tasks():
    text = "\n".join(p.read_text() for p in TASK_FILES)
    assert not re.search(r"curl[^\n]*\|\s*(ba)?sh", text)


def test_memory_budget_fits():
    """B31: macOS + models + the Colima VM must fit in unified memory."""
    used = VARS["macos_reserve_gb"] + VARS["model_budget_gb"] + VARS["colima_memory_gb"] + VARS["sandpit_memory_gb"]
    assert used <= VARS["total_memory_gb"], f"budget uses {used} GB of {VARS['total_memory_gb']} GB"
    assert VARS["model_budget_gb"] >= 12, "leave room for at least a 4-bit 14B model"


def test_platform_user_is_not_an_admin_name():
    assert VARS["platform_user"] not in {"root", "admin", "administrator"}


def test_colima_daemon_runs_as_platform_user_with_fixed_resources():
    plist = plistlib.loads(render(ROLES / "colima" / "templates" / "colima.plist.j2").encode())
    assert plist["UserName"] == VARS["platform_user"]
    args = plist["ProgramArguments"]
    assert args[args.index("--cpu") + 1] == str(VARS["colima_cpus"])
    assert args[args.index("--memory") + 1] == str(VARS["colima_memory_gb"])
    assert plist["EnvironmentVariables"]["HOME"] == f"/Users/{VARS['platform_user']}"


def test_attestation_daemon_runs_root_owned_code_in_isolated_mode():
    plist = plistlib.loads(render(ROLES / "attestation" / "templates" / "attest.plist.j2").encode())
    args = plist["ProgramArguments"]
    assert "-E" in args and "-s" in args, "ignore PYTHON* env vars and user site-packages as root"
    assert plist["WorkingDirectory"].startswith(VARS["deploy_root"])
    assert not plist["WorkingDirectory"].startswith("/Users/")
    assert "UserName" not in plist  # runs as root because several checks need it
    assert plist["RunAtLoad"] is True, "attest after every boot, not only nightly (B57)"
    assert args[0] == VARS["root_python"], "Homebrew's Python belongs to the admin account, not to root"
    assert not args[0].startswith((VARS["homebrew_prefix"], "/Users/"))


def test_what_root_runs_by_itself_works_on_apples_older_python():
    """Apple's Command Line Tools ship Python 3.9, and the rest of the platform is written for 3.12."""
    package = ANSIBLE.parents[1] / "src" / "agent_platform"
    for name in ("__init__.py", "host/__init__.py", "host/attest.py", "host/runs.py"):
        tree = ast.parse((package / name).read_text(), feature_version=(3, 9))
        taken = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "datetime" for a in n.names}
        assert "UTC" not in taken, f"{name}: datetime.UTC arrived in Python 3.11"
        imports = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module]
        ours = {m for m in imports if m.startswith("agent_platform")}
        assert ours <= {"agent_platform.host"}, f"{name}: check {ours} on Python 3.9 and list it here"


@pytest.mark.parametrize("password_auth, expected", [(False, "no"), (True, "yes")])
def test_sshd_drop_in(password_auth, expected):
    text = render(ROLES / "hardening" / "templates" / "sshd-platform.conf.j2",
                  ssh_password_authentication=password_auth)
    settings = dict(line.split(None, 1) for line in text.splitlines() if line and not line.startswith("#"))
    assert settings["PermitRootLogin"] == "no"
    assert settings["PasswordAuthentication"] == expected
    assert settings["AllowUsers"] == "admin"
    assert settings["AllowTcpForwarding"] == "no"


def test_launch_daemon_templates_exist_where_the_include_looks():
    """role_path is worked out inside the included role, so callers must use playbook_dir."""
    includes = [t for _, t in tasks()
                if t.get("ansible.builtin.include_role", {}).get("tasks_from") == "launch_daemon"]
    assert includes
    for task in includes:
        path = task["vars"]["daemon_template"]
        assert "role_path" not in path, f"{task['name']}: role_path would point at roles/common"
        assert Path(path.replace("{{ playbook_dir }}", str(ANSIBLE))).is_file(), path


def test_platform_daemons_get_a_log_file_they_can_write():
    """launchd won't start a daemon (exit 78) whose user can't open its log in root's log directory."""
    shared = {t["vars"]["daemon_name"] for _, t in tasks()
              if t.get("ansible.builtin.include_role", {}).get("tasks_from") == "launch_daemon"}
    log_task = yaml.safe_load((ROLES / "common" / "tasks" / "launch_daemon.yml").read_text())[0]["ansible.builtin.file"]
    assert (log_task["state"], log_task["owner"]) == ("touch", "{{ platform_user }}")
    for template in ROLES.glob("*/templates/*.plist.j2"):
        text = template.read_text()
        if "<key>UserName</key>" not in text:
            continue  # runs as root
        if "{{ log_dir }}" not in text:
            # A one-off job, which logs in a directory the platform user owns.
            assert set(re.findall(r"<string>\{\{ (\w+) \}\}/\S+\.log</string>", text)) == {"identity_dir"}
            continue
        name = template.name.removesuffix(".plist.j2")
        assert name in shared, f"{name}: install it with common/launch_daemon, which creates its log"
        logs = set(re.findall(r"<string>\{\{ log_dir \}\}/(\S+\.log)</string>", text))
        assert logs == {f"{name}.log"}, f"{name}: logs to {logs}"


def test_first_image_downloads_outlast_colimas_dns_setup():
    """Docker answers before Colima has written the VM's resolv.conf, so one try is not enough."""
    up = next(t for n, t in tasks() if n == "monitoring: Start or update the monitoring stack")
    assert up["until"] == "compose_up.rc == 0"
    assert up["retries"] * up["delay"] >= 120


def test_colima_opens_no_network_listeners_for_the_vm():
    """Lima opens VM ports below 1024 on every Mac address, and Colima forwards 0.0.0.0 to 0.0.0.0."""
    rules = yaml.safe_load((ROLES / "colima" / "files" / "lima-override.yaml").read_text())["portForwards"]
    blocked = {(r["guestIP"], r["guestIPMustBeZero"], *r["guestPortRange"]) for r in rules
               if r["ignore"] and r["proto"] == "any"}
    assert blocked == {("0.0.0.0", False, 1, 1023), ("0.0.0.0", True, 1, 65535)}
    copy = next(t["ansible.builtin.copy"] for n, t in tasks() if n == "colima: Keep the VM's own services off the network")
    assert copy["dest"].endswith("/.colima/_lima/_config/override.yaml")


def test_everything_the_containers_publish_is_loopback_only():
    for compose in MAC.glob("*/compose.yaml"):
        for name, service in yaml.safe_load(compose.read_text())["services"].items():
            for port in service.get("ports", []):
                assert str(port).startswith("127.0.0.1:"), f"{compose.parent.name}/{name} publishes {port}"
                assert int(str(port).split(":")[1]) >= 1024, f"{port}: Lima is told not to forward this"


def test_tasks_run_as_the_platform_user_need_nothing_from_the_admins_home():
    """The admin's home is private: its .venv and Ansible's temp files are out of reach."""
    host = yaml.safe_load((ANSIBLE / "inventory.yml").read_text())["all"]["hosts"]["localhost"]
    assert host["ansible_python_interpreter"] == "{{ python_bin }}"
    assert host["ansible_pipelining"] is True


def test_sshd_config_is_checked_without_host_keys():
    from agent_platform.host import attest

    # Remote Login has never been on (B56), so the Mac has no host keys; -t and -T need them.
    tasks = yaml.safe_load((ROLES / "hardening" / "tasks" / "main.yml").read_text())
    validate = [t["ansible.builtin.template"]["validate"] for t in tasks
                if t.get("ansible.builtin.template", {}).get("src") == "sshd-platform.conf.j2"]
    assert validate == ["/usr/sbin/sshd -G -f %s"]
    assert [c.cmd for c in attest.checks() if c.cmd[0] == "sshd"] == [("sshd", "-G")]


def test_default_is_key_only_ssh():
    assert VARS["ssh_password_authentication"] is False


def test_pmset_never_sleeps_and_restarts_after_power_loss():
    assert VARS["pmset_settings"]["sleep"] == 0
    assert VARS["pmset_settings"]["autorestart"] == 1


def test_the_playbook_ends_by_saving_a_fresh_attestation():
    """The heartbeat reports the saved result, so a run must not leave the one from before its changes."""
    [play] = yaml.safe_load((ANSIBLE / "site.yml").read_text())
    last = play["post_tasks"][-1]
    assert last["ansible.builtin.command"] == "launchctl kickstart -k system/{{ launchd_prefix }}.attest"
    assert last["become"] is True


def test_the_root_key_is_made_by_launchd_and_only_then_pinned():
    """The Secure Enclave lets only launchd's jobs use a key that a launchd job made, and the
    pin must never be taken from a key that was already lying there (B83)."""
    [make] = [t for t in yaml.safe_load((ROLES / "appliance" / "tasks" / "main.yml").read_text()) if "block" in t]
    assert make["when"] == ("not identity_files.results[1].stat.exists and "
                            "not identity_files.results[2].stat.exists")
    steps = make["block"]
    assert steps[1]["ansible.builtin.command"].startswith("launchctl bootstrap system ")
    creates = [t for t in steps if "create" in str(t.get("ansible.builtin.command", {})) and "se_sign_bin" in str(t)]
    assert not creates, "the key must not be created outside launchd"
    plist = plistlib.loads(render(ROLES / "appliance" / "templates" / "create-root-key.plist.j2").encode())
    assert plist["UserName"] == VARS["platform_user"]
    assert plist["ProgramArguments"] == [
        "/opt/agent-platform/bin/se-sign", "create", "--key", "/Users/platform/identity/root.key"]
    assert "bootout" in make["always"][0]["ansible.builtin.command"]
    assert "se-sign create" not in (ROOT / "docs" / "mac-setup.md").read_text()


def test_attestation_and_playbook_agree():
    """The nightly check must test what the playbook sets."""
    from agent_platform.host import attest

    assert attest.PLATFORM_USER == VARS["platform_user"]
    assert attest.PLATFORM_GROUP == VARS["platform_group"]
    assert set(attest.DATA_DIRS) == set(VARS["platform_data_dirs"])
    assert attest.LAUNCHD_PREFIX == VARS["launchd_prefix"]
    for key, value in attest.PMSET_REQUIRED.items():
        assert str(VARS["pmset_settings"][key]) == value
    for key in attest.SOFTWAREUPDATE_REQUIRED:
        assert VARS["softwareupdate_settings"][key] is True


def test_bootstrap_script_is_strict_and_parses():
    script = MAC / "bootstrap.sh"
    assert os.access(script, os.X_OK), "bootstrap.sh must be executable"
    text = script.read_text()
    assert "set -euo pipefail" in text
    assert not re.search(r"curl[^\n]*\|\s*(ba)?sh|bash -c \"\$\(curl", text), "never pipe downloads into a shell"
    subprocess.run(["bash", "-n", str(script)], check=True)


# The only third-party taps allowed, each recorded in DECISIONS.md, with the formulae
# each may supply. Anything else from outside homebrew/core fails the test.
REVIEWED_TAPS = {
    "vllm-project/vllm-metal": {
        "url": "https://github.com/vllm-project/vllm-metal",
        "formulae": {"vllm-project/vllm-metal/vllm-metal"},  # B52
    },
}


def test_brewfile_has_no_casks_and_only_reviewed_taps():
    lines = [l.split("#")[0].strip() for l in (MAC / "Brewfile").read_text().splitlines()]
    entries = [l for l in lines if l]
    assert entries, "Brewfile is empty"
    allowed_formulae = set().union(*(t["formulae"] for t in REVIEWED_TAPS.values()))
    bad = []
    for entry in entries:
        tap = re.fullmatch(r'tap "([^"]+)", "([^"]+)"', entry)
        brew = re.fullmatch(r'brew "([^"]+)"(, trusted: true)?', entry)
        if tap:
            name, url = tap.groups()
            if REVIEWED_TAPS.get(name, {}).get("url") != url:
                bad.append(entry)
        elif brew:
            name, trusted = brew.groups()
            # Homebrew 6 loads a third-party formula only if it is trusted. Trust exactly the
            # reviewed formulae; a trusted tap would let in everything it ever publishes.
            if ("/" in name and name not in allowed_formulae) or ("/" in name) != bool(trusted):
                bad.append(entry)
        else:
            bad.append(entry)
    assert not bad, f"only core formulae and reviewed taps; record any new one first: {bad}"


def test_every_tapped_formula_has_its_tap_declared():
    text = (MAC / "Brewfile").read_text()
    for name, tap in REVIEWED_TAPS.items():
        for formula in tap["formulae"]:
            if f'brew "{formula}", trusted: true' in text:
                assert f'tap "{name}", "{tap["url"]}"' in text


def _plist(role: str, name: str) -> dict:
    return plistlib.loads(render(ROLES / role / "templates" / name).encode())


def test_node_exporter_listens_on_loopback_only_as_platform_user():
    plist = _plist("monitoring", "node-exporter.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    assert "--web.listen-address=127.0.0.1:9100" in plist["ProgramArguments"]


def test_heartbeat_runs_every_minute_as_platform_user_from_root_owned_code():
    plist = _plist("monitoring", "heartbeat.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    assert plist["StartInterval"] == 60
    assert plist["WorkingDirectory"].startswith(VARS["deploy_root"])
    args = plist["ProgramArguments"]
    assert args[args.index("--url") + 1] == "http://watchman:9101/heartbeat"


def test_the_old_journal_copy_is_unloaded_and_removed():
    tasks = yaml.safe_load((ROOT / "mac" / "ansible" / "roles" / "analytics" / "tasks" / "main.yml").read_text())
    assert any("bootout" in task.get("ansible.builtin.command", "") for task in tasks)
    gone = next(task for task in tasks if "loop" in task)
    assert gone["ansible.builtin.file"]["state"] == "absent"
    assert "{{ platform_home }}/data/journal-snapshot" in gone["loop"]
    assert not any(path.endswith("data/journal") for path in gone["loop"])  # never the journal itself


def test_the_patching_check_runs_as_platform_user_from_root_owned_code():
    plist = _plist("patching", "patching.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    assert plist["WorkingDirectory"].startswith(VARS["deploy_root"])
    args = plist["ProgramArguments"]
    assert args[args.index("-m") + 1] == "agent_platform.host.patching"
    assert args[args.index("--osv") + 1].startswith(VARS["deploy_root"])
    assert "RunAtLoad" not in plist and "KeepAlive" not in plist
    # Every compose file whose containers the Mac runs is checked.
    assert len([a for a in args if a.endswith("compose.yaml")]) == len(list((ROLES.parent.parent).glob("*/compose.yaml")))


def test_colima_mounts_only_what_containers_use_and_logs_read_only():
    args = _plist("colima", "colima.plist.j2")["ProgramArguments"]
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "--mount"]
    home = f"/Users/{VARS['platform_user']}"
    assert mounts == [f"{home}/{d}:w" for d in ("appliance", "monitoring", "agents", "data")] + [VARS["log_dir"]]
    # The Vault key and the Secure Enclave key handle never reach the VM (decision B85 review, M1).
    assert f"{home}:w" not in mounts and f"{home}/.oci:w" not in mounts and f"{home}/identity:w" not in mounts


def test_vllm_serves_the_chosen_variant_on_loopback_as_platform_user():
    plist = _plist("local_models", "vllm.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    args = plist["ProgramArguments"]
    assert args[:3] == [f"{VARS['homebrew_prefix']}/bin/vllm", "serve",
                        VARS["local_model_variants"][VARS["local_model_variant"]]]
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "8000"
    assert args[args.index("--served-model-name") + 1] == "local"
    env = plist["EnvironmentVariables"]
    assert env["HF_HOME"].startswith(f"/Users/{VARS['platform_user']}/data/models/")
    assert env["HF_HUB_DISABLE_TELEMETRY"] == "1" and env["VLLM_NO_USAGE_STATS"] == "1"


def test_vllm_memory_share_stays_inside_the_model_budget():
    share = float(VARS["local_model_gpu_memory_utilization"])
    assert share * VARS["total_memory_gb"] <= VARS["model_budget_gb"]


def test_model_variants_differ_only_in_bit_width():
    variants = VARS["local_model_variants"]
    assert set(variants) == {"4bit", "8bit"}
    assert variants["4bit"].replace("4bit", "8bit") == variants["8bit"]


def test_litellm_routes_to_the_served_model_name():
    from agent_platform.appliance import render

    from agent_platform.identity.registry import load

    local = next(m for m in render.litellm_config(load())["model_list"] if m["model_name"] == "local")["litellm_params"]
    assert local["api_base"] == f"http://host.docker.internal:{VARS['local_model_port']}/v1"
    assert local["model"] == f"hosted_vllm/{VARS['local_model_served_name']}"
    assert render.LOCAL_MODEL_PORT == VARS["local_model_port"]


def test_every_install_fetches_the_secrets_before_the_appliance_starts():
    """A key replaced in Vault is used by that install, not the one after the next night's fetch."""
    task = _role_tasks("secrets")["Fetch the secrets now, so that a replaced one is used by this install"]
    assert task["ansible.builtin.command"]["argv"][3:6] == ["-m", "agent_platform.secrets.fetch", "run"]
    assert task["become_user"] == "{{ platform_user }}" and task["failed_when"] is False
    roles = yaml.safe_load((ROOT / "mac" / "ansible" / "site.yml").read_text())[0]["roles"]
    assert roles.index("secrets") < roles.index("appliance")


def test_secrets_fetcher_runs_as_platform_user_at_boot_and_retries():
    plist = _plist("secrets", "secrets.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}, "retry after a failure, not after success"
    assert plist["ThrottleInterval"] >= 60
    args = plist["ProgramArguments"]
    assert args[1:5] == ["-E", "-s", "-m", "agent_platform.secrets.fetch"]
    assert plist["WorkingDirectory"].startswith(VARS["deploy_root"])


def test_oci_config_names_the_macs_own_key_and_london():
    fake = "ocid" + "1.user.oc1.." + "a" * 20  # built so the repo's OCID scan stays strict
    text = render(ROLES / "secrets" / "templates" / "oci-config.j2", oci_user_ocid=fake,
                  oci_tenancy_ocid=fake, oci_fingerprint={"stdout": "aa:bb"})
    assert "region=uk-london-1" in text
    assert f"key_file=/Users/{VARS['platform_user']}/.oci/oci_api_key.pem" in text


def test_the_macs_ocids_stay_out_of_the_repo():
    assert "mac/ansible/host_vars/" in (ROOT / ".gitignore").read_text().splitlines()
    # The private key is only ever created and chmodded; only the public half is read back.
    for name, task in tasks():
        if name.startswith("secrets:") and module_of(task) == "ansible.builtin.slurp":
            assert task["ansible.builtin.slurp"]["src"].endswith("_public.pem")


def test_new_code_and_config_reach_the_running_appliance():
    """The issuer, Envoy and LiteLLM read theirs only when they start."""
    tasks = {t["name"]: t for t in yaml.safe_load((ROLES / "appliance" / "tasks" / "main.yml").read_text())}
    issuer = next(t for n, t in tasks.items() if n.startswith("Issuer daemon"))
    assert "platform_code.changed" in issuer["vars"]["daemon_reload"]
    copied = [t for t in yaml.safe_load((ROLES / "attestation" / "tasks" / "main.yml").read_text())
              if t.get("register") == "platform_code"]
    assert copied and "src/agent_platform" in copied[0]["ansible.builtin.copy"]["src"]

    services = yaml.safe_load((ROOT / "mac" / "appliance" / "compose.yaml").read_text())["services"]
    order = tasks["Fingerprint the config Envoy and LiteLLM start from"]["loop"]
    env = tasks["Start the appliance"]["environment"]
    for i, name in enumerate(order):
        var = f"{name.upper()}_CONFIG_SHA"
        assert f"'{var}': appliance_config.results[{i}].stat.checksum" in env
        assert var in services[name]["labels"]["config-sha256"]


def test_opa_is_recreated_when_its_rules_or_the_registry_change():
    """Its own watching missed the change that let `execution` in, on 23 December 2026."""
    tasks = _role_tasks("appliance")
    files = tasks["Fingerprint the rules and data OPA decides from"]
    assert files["ansible.builtin.find"]["get_checksum"] is True
    opa = yaml.safe_load((ROOT / "mac" / "appliance" / "compose.yaml").read_text())["services"]["opa"]
    mounted = {v.split(":")[0].removeprefix("./") for v in opa["volumes"]}
    assert {p.removeprefix("{{ appliance_dir }}/") for p in files["ansible.builtin.find"]["paths"]} == mounted
    env = tasks["Start the appliance"]["environment"]
    assert "'OPA_CONFIG_SHA': opa_files.files | sort(attribute='path')" in env
    assert "OPA_CONFIG_SHA" in opa["labels"]["config-sha256"]


def test_issuer_runs_as_platform_user_from_the_root_owned_venv():
    plist = _plist("appliance", "issuer.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    args = plist["ProgramArguments"]
    assert args[0] == f"{VARS['deploy_root']}/venv/bin/python" and "-E" in args
    assert args[args.index("-m") + 1] == "agent_platform.identity.issuerd"
    assert args[args.index("--root-pub") + 1].startswith(VARS["deploy_root"]), "the pin is root-owned"
    assert plist["KeepAlive"] is True and plist["RunAtLoad"] is True


def _role_tasks(role: str) -> dict[str, dict]:
    return {t["name"]: t for t in yaml.safe_load((ROLES / role / "tasks" / "main.yml").read_text())}


def test_kill_switch_starts_engaged_and_is_never_overwritten():
    task = next(t for n, t in _role_tasks("appliance").items() if n.startswith("Engage the kill switch"))
    copy = task["ansible.builtin.copy"]
    assert json.loads(copy["content"]) == {"engaged": True}
    assert copy["force"] is False


def test_appliance_only_starts_when_nothing_is_missing():
    task = _role_tasks("appliance")["Start the appliance"]
    assert task["when"] == "appliance_missing | length == 0"
    assert task["become_user"] == "{{ platform_user }}"


def test_runtime_packages_install_from_hashes_only():
    task = next(t for n, t in _role_tasks("attestation").items() if n.startswith("Install the runtime packages"))
    argv = task["ansible.builtin.command"]["argv"]
    assert "--require-hashes" in argv and "--no-deps" in argv and "--only-binary=:all:" in argv
    assert argv[0] == "{{ venv_python }}"


def test_backup_runs_nightly_and_after_a_restart_from_root_owned_code():
    plist = _plist("backup", "backup.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    assert plist["WorkingDirectory"].startswith(VARS["deploy_root"])
    assert plist["StartCalendarInterval"] == {"Hour": 3, "Minute": 30} and plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    args = plist["ProgramArguments"]
    home = f"/Users/{VARS['platform_user']}"
    assert args[args.index("--journal") + 1] == f"{home}/data/journal/journal.db"
    assert "--prices" in args and str(nightly.PRICES) == f"{home}/data/marketdata/tiingo"  # the price job's folder (B412)
    settings = [args[i + 1] for i, a in enumerate(args) if a == "--settings"]
    assert settings == [f"{home}/backup-settings/localhost.yml", f"{home}/backup-settings/local.auto.tfvars.json"]
    # The containers' VM can't see the settings.
    assert "backup-settings" not in VARS["colima_mounts"]


def test_platformd_listens_on_loopback_and_runs_as_platform_user():
    from agent_platform import platformd

    assert platformd.HOST == "127.0.0.1"
    plist = _plist("platformd", "platformd.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    args = plist["ProgramArguments"]
    assert args[0] == f"{VARS['deploy_root']}/venv/bin/python" and args[4] == "agent_platform.platformd"
    home = f"/Users/{VARS['platform_user']}"
    assert args[args.index("--root-pub") + 1].startswith(VARS["deploy_root"]), "the pin is root-owned"
    assert args[args.index("--journal") + 1] == f"{home}/data/journal/journal.db"
    assert args[args.index("--killswitch") + 1] == f"{home}/appliance/state/killswitch/data.json"
    assert plist["KeepAlive"] is True and plist["RunAtLoad"] is True
    assert "platform_code.changed" in _role_tasks("platformd")["Platform services daemon"]["vars"]["daemon_reload"]


def test_image_pins_are_checked_before_the_monday_drift_check():
    from agent_platform.agents.ops import jobs

    plist = _plist("agents", "image-pins.plist.j2")
    assert plist["StartCalendarInterval"]["Hour"] < jobs.DIGEST_HOUR
    stacks = {Path(a).parent.name for a in plist["ProgramArguments"] if a.endswith("compose.yaml")}
    assert stacks == {p.parent.name for p in MAC.glob("*/compose.yaml")}


def test_agents_get_hash_checked_linux_packages_and_restart_on_new_code():
    install = yaml.safe_load((ROLES / "agents" / "tasks" / "main.yml").read_text())
    steps = {t["name"]: t for t in flat(install)}
    argv = steps["Install the packages for Linux (hash-checked wheels only)"]["ansible.builtin.command"]["argv"]
    assert {"--require-hashes", "--no-deps", "--only-binary=:all:", "manylinux2014_aarch64"} <= set(argv)
    names = list(steps)
    assert names.index("Mark them as complete") > names.index("Install the packages for Linux (hash-checked wheels only)")
    start = steps["Start the agents"]
    assert start["when"] == "appliance_missing | length == 0" and start["become_user"] == "{{ platform_user }}"
    assert "agent_runtime.files" in start["environment"] and "PLATFORM_UID" in start["environment"]
    ops = yaml.safe_load((MAC / "agents" / "compose.yaml").read_text())["services"]["ops"]
    assert "AGENT_RUNTIME_SHA" in ops["labels"]["runtime-sha256"] and "PLATFORM_UID" in ops["user"]


def test_the_appliance_and_its_services_start_before_the_agents():
    [play] = yaml.safe_load((ANSIBLE / "site.yml").read_text())
    roles = play["roles"]
    assert roles.index("appliance") < roles.index("platformd") < roles.index("agents")


def test_the_demo_check_runs_before_the_london_open_and_retries_hourly():
    """B160. As the platform account, from root-owned code, reading the journal on the Mac."""
    plist = _plist("agents", "investment-check.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    args = plist["ProgramArguments"]
    assert args[0] == f"{VARS['deploy_root']}/venv/bin/python" and args[4] == "agent_platform.investment.daily"
    home = f"/Users/{VARS['platform_user']}"
    assert args[args.index("--journal") + 1] == f"{home}/data/journal/journal.db"
    assert args[args.index("--killswitch") + 1] == f"{home}/appliance/state/killswitch/data.json"
    assert args[args.index("--registry") + 1] == f"{VARS['deploy_root']}/config/agents.json"
    assert plist["StartCalendarInterval"] == {"Hour": 6, "Minute": 30} and plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False} and plist["ThrottleInterval"] == 3600
    assert plist["EnvironmentVariables"]["DOCKER_HOST"].startswith("unix://")


def test_the_ops_test_runs_beside_the_agent_before_the_backup():
    """B172: it is the platform's own job, it never gets the agent's identity, and the night's
    backup (03:30) and reporting copy (04:15) hold its scores."""
    text = (ROLES / "agents" / "templates" / "eval-ops.plist.j2").read_text()
    assert "<string>agent_platform.evals.ops</string>" in text and "identity" not in text
    hour, minute = (int(n) for n in re.findall(r"<integer>(\d+)</integer>", text))
    assert (hour, minute) == (1, 30)
    assert "{{ log_dir }}/eval-ops.log" in text  # named in the AgentEvalMissed alert
    cases = _role_tasks("agents")["The ops agent's test cases"]["ansible.builtin.copy"]
    assert cases["dest"] == "{{ deploy_root }}/config/ops-eval.yaml" and cases["dest"] in text


def test_the_web_readers_test_runs_after_the_ops_one_and_before_the_backup():
    """B217"""
    text = (ROLES / "agents" / "templates" / "eval-readers.plist.j2").read_text()
    assert "<string>agent_platform.evals.readers</string>" in text and "identity" not in text
    assert [int(n) for n in re.findall(r"<integer>(\d+)</integer>", text)] == [2, 0]
    assert "{{ log_dir }}/eval-readers.log" in text  # named in the AgentEvalMissed alert
    cases = _role_tasks("agents")["The web-reading agents' test cases"]["ansible.builtin.copy"]
    assert cases["dest"] == "{{ deploy_root }}/config/readers-eval.yaml" and cases["dest"] in text


def test_every_case_file_for_comparing_models_reaches_the_mac():
    task = _role_tasks("local_models")["Deploy the model comparison cases as JSON (read by agent_platform.models.compare)"]
    assert set(task["loop"]) == set(compare.FILES.values())


def test_the_gateway_waits_for_its_trading_212_key_only_when_it_needs_one():
    """B163. The secrets job runs again when the registry changes, and Envoy never starts without the key."""
    secrets = _role_tasks("secrets")
    assert secrets["Deploy the agent registry as JSON (read by the fetcher; standard library only)"]["register"] == "secrets_registry"
    assert "secrets_registry.changed" in secrets["Fetch secrets at boot, daily, and again after a failure"]["vars"]["daemon_reload"]
    tasks = _role_tasks("appliance")
    assert tasks["Wait for the secrets job to bring the gateway its key"]["when"] == "broker_gateway_live | bool"
    assert "key.json'] if broker_gateway_live | bool else []" in tasks["Check what the appliance needs"]["loop"]
    folders = {d["path"]: d["mode"] for d in tasks["Create the appliance's runtime directories"]["loop"]}
    assert folders["{{ appliance_dir }}/secrets/broker"] == "0700"


def test_tailscales_service_runs_a_copy_only_root_can_change():
    """It runs as root (B30), so never straight from Homebrew, and the old job is only removed once it works."""
    role = ROOT / "mac" / "ansible" / "roles" / "tailscale"
    plist = (role / "templates" / "tailscaled.plist.j2").read_text()
    assert "<string>{{ deploy_root }}/bin/tailscaled</string>" in plist
    assert "UserName" not in plist and "{{ homebrew_prefix }}" not in plist
    tasks = yaml.safe_load((role / "tasks" / "main.yml").read_text())
    [switch] = [t for t in tasks if "block" in t]
    names = [t["name"] for t in switch["block"]]
    assert names.index("Wait for the Mac to be back on the tailnet") < names.index(
        "Remove Homebrew's job, so a restart can't start a second one")
    assert "Start Homebrew's job again" in [t["name"] for t in switch["rescue"]]
    assert "ansible.builtin.fail" in switch["rescue"][-1]


def _vm_updates() -> str:
    return (ROLES / "colima" / "files" / "vm-updates.sh").read_text()


def test_the_linux_machine_updates_itself_and_never_restarts_itself():
    script = _vm_updates()
    assert 'APT::Periodic::Unattended-Upgrade "1";' in script
    assert 'Unattended-Upgrade::Automatic-Reboot "false";' in script
    assert "Allowed-Origins" not in script  # Ubuntu's own choice: release and security, nothing wider
    # Only an install restarts it, and only when an update asks for that.
    restart = next(t for n, t in tasks() if n == "colima: Restart it")
    assert restart["when"] == "vm_restart.rc == 0"


def test_its_updates_keep_clear_of_the_macs_daily_jobs():
    """No daily job starts within the hour around the machine's updates (B297)."""
    times = [int(h) * 60 + int(m) for h, m in re.findall(r"OnCalendar=\S+ (\d\d):(\d\d)", _vm_updates())]
    assert len(times) == 2
    for path in ROLES.glob("*/templates/*.plist.j2"):
        for hour, minute in re.findall(
            r"<key>Hour</key>\s*<integer>(\d+)</integer>\s*<key>Minute</key>\s*<integer>(\d+)</integer>",
            path.read_text(),
        ):
            at = int(hour) * 60 + int(minute)
            assert not times[0] - 30 <= at <= times[1] + 30, f"{path.name} runs at {hour}:{minute}"


def test_a_failed_update_does_not_stop_the_install():
    """Stopping would leave the kill switch on over something the daily check reports anyway."""
    blocks = yaml.safe_load((ROLES / "colima" / "tasks" / "main.yml").read_text())
    updates = next(t for t in blocks if t["name"] == "Bring the machine up to date")
    assert [module_of(t) for t in updates["rescue"]] == ["ansible.builtin.debug"]
    assert any("unattended-upgrade" in str(t) for t in updates["block"])


def test_the_install_waits_for_the_machines_own_update_run():
    """Turning the timers on can start one, and apt-get fails rather than wait for the list's lock."""
    steps = dict(tasks())
    for name in ("Fetch its list of updates", "Install the security updates that are waiting (can take some minutes)"):
        step = steps[f"colima: {name}"]
        assert step["until"].endswith(".rc == 0") and step["retries"] * step["delay"] >= 600, name
