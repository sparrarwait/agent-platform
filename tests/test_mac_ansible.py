"""Static checks on the Mac configuration code (increment 1).

The playbook can only really run on the Mac, so CI checks everything that can be checked
without one: syntax, module hygiene, idempotency markers, rendered templates, and the
resource budget. The Mac itself is checked by src/agent_platform/host/attest.py.
"""

from __future__ import annotations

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


def tasks() -> list[tuple[str, dict]]:
    out = []
    for path in TASK_FILES:
        for task in yaml.safe_load(path.read_text()) or []:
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
    used = VARS["macos_reserve_gb"] + VARS["model_budget_gb"] + VARS["colima_memory_gb"]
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


@pytest.mark.parametrize("password_auth, expected", [(False, "no"), (True, "yes")])
def test_sshd_drop_in(password_auth, expected):
    text = render(ROLES / "hardening" / "templates" / "sshd-platform.conf.j2",
                  ssh_password_authentication=password_auth)
    settings = dict(line.split(None, 1) for line in text.splitlines() if line and not line.startswith("#"))
    assert settings["PermitRootLogin"] == "no"
    assert settings["PasswordAuthentication"] == expected
    assert settings["AllowUsers"] == "admin"
    assert settings["AllowTcpForwarding"] == "no"


def test_default_is_key_only_ssh():
    assert VARS["ssh_password_authentication"] is False


def test_pmset_never_sleeps_and_restarts_after_power_loss():
    assert VARS["pmset_settings"]["sleep"] == 0
    assert VARS["pmset_settings"]["autorestart"] == 1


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


def test_brewfile_has_no_casks_or_third_party_taps():
    lines = [l.split("#")[0].strip() for l in (MAC / "Brewfile").read_text().splitlines()]
    entries = [l for l in lines if l]
    assert entries, "Brewfile is empty"
    bad = [l for l in entries if not l.startswith('brew "')]
    assert not bad, f"only core formulae; review and record any cask or tap first: {bad}"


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


def test_colima_mounts_home_and_logs_read_only():
    args = _plist("colima", "colima.plist.j2")["ProgramArguments"]
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "--mount"]
    assert mounts == [f"/Users/{VARS['platform_user']}:w", VARS["log_dir"]]
