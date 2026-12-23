"""Tests for the Vault secret fetcher (decisions B59, B61, B80)."""

from __future__ import annotations

import base64
import json
import re
import stat
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from agent_platform.appliance import render
from agent_platform.identity import registry
from agent_platform.secrets import fetch
from agent_platform.secrets.fetch import Proc, SecretError

ROOT = Path(__file__).resolve().parents[1]
# Built at run time so the repo's own identifier and secret scans stay strict.
VAULT = "ocid" + "1.vault.oc1.uk-london-1." + "b" * 13 + "." + "a" * 60  # the shape Oracle really uses
ANTHROPIC_KEY = "sk-" + "ant-" + "x" * 40
T212 = {"api_key": "demo-key-1234567", "api_secret": "demo-secret-7654321"}
TELEGRAM_TOKEN = "123456789:" + "A" * 35
TELEGRAM = {"token": TELEGRAM_TOKEN, "chat_id": "-1001234567890"}


@pytest.fixture
def settings(tmp_path):
    return fetch.Settings(
        vault_id=VAULT, region="uk-london-1", oci_config=tmp_path / "oci" / "config",
        oci_bin=Path("/opt/homebrew/bin/oci"), appliance_dir=tmp_path / "appliance",
        agents_dir=tmp_path / "agents", registry=ROOT / "config" / "agents.yaml",
        monitoring_dir=tmp_path / "monitoring",
    )


@pytest.fixture
def reg():
    return registry.load(ROOT / "config" / "agents.yaml")


def bundle(value: bytes) -> bytes:
    return json.dumps({"data": {"secret-bundle-content": {
        "content-type": "BASE64", "content": base64.b64encode(value).decode()}}}).encode()


def vault(values: dict[str, bytes], calls: list | None = None):
    def runner(cmd):
        if calls is not None:
            calls.append(list(cmd))
        name = cmd[cmd.index("--secret-name") + 1]
        if name not in values:
            return Proc(1, b"", b'{"code": "NotAuthorizedOrNotFound", "status": 404}')
        return Proc(0, bundle(values[name]), b"")
    return runner


GOOD = {fetch.ANTHROPIC: ANTHROPIC_KEY.encode(), fetch.T212_DEMO: json.dumps(T212).encode(),
        fetch.MAC_TELEGRAM: json.dumps(TELEGRAM).encode()}


# --- who gets what -------------------------------------------------------------------

def test_only_the_broker_agent_gets_the_trading_212_secret(settings, reg):
    deliveries = fetch.plan(settings, reg)
    t212 = [d for d in deliveries if d.bundle == fetch.T212_DEMO]
    assert [d.path.parent.parent.name for d in t212] == ["execution"]
    brokers = [a.name for a in reg.agents.values() if a.broker]
    assert brokers == ["execution"]
    assert [d.bundle for d in deliveries].count(fetch.ANTHROPIC) == 1


def test_once_the_gateway_makes_the_calls_it_alone_holds_the_key(settings, reg, capsys):
    """B163. Switching the route on moves the key from the agent to Envoy; switching it off moves it back."""
    agent = settings.agents_dir / "execution" / "secrets" / "t212.json"
    envoy = settings.appliance_dir / "secrets" / "broker" / "key.json"
    on = replace(reg, broker_gateway=registry.BrokerGateway(live=True))
    assert fetch.run(settings, reg, vault(GOOD)) == [] and agent.exists() and not envoy.exists()
    assert fetch.run(settings, on, vault(GOOD)) == [] and envoy.exists() and not agent.exists()
    secret = json.loads(envoy.read_text())["resources"][0]
    basic = base64.b64encode(f"{T212['api_key']}:{T212['api_secret']}".encode()).decode()
    assert secret["name"] == render.BROKER_KEY_NAME
    assert secret["generic_secret"]["secret"]["inline_string"] == f"Basic {basic}"
    assert stat.S_IMODE(envoy.stat().st_mode) == 0o600 and stat.S_IMODE(envoy.parent.stat().st_mode) == 0o700
    assert fetch.run(settings, reg, vault(GOOD)) == [] and agent.exists() and not envoy.exists()
    assert basic not in capsys.readouterr().err


def test_every_planned_secret_is_one_oci_may_read():
    # Mirrors infra/oci/secrets.tf (B61): the Mac may read exactly these names.
    tf = (ROOT / "infra" / "oci" / "secrets.tf")
    if not tf.exists():
        pytest.skip("infra/oci/secrets.tf not on this branch yet")
    text = tf.read_text()
    for name in fetch.ALLOWED_SECRETS:
        assert f'"{name}"' in text


def test_there_is_no_live_trading_secret():
    assert not [s for s in fetch.ALLOWED_SECRETS if "live" in s]


def test_unlisted_secrets_are_refused_before_any_call(settings):
    calls = []
    with pytest.raises(SecretError, match="unlisted"):
        fetch.fetch_secret("t212-live-api", settings, vault(GOOD, calls))
    assert calls == []


# --- a full run ----------------------------------------------------------------------

def test_run_delivers_private_files(settings, reg):
    calls = []
    assert fetch.run(settings, reg, vault(GOOD, calls)) == []
    env = settings.appliance_dir / "secrets" / "litellm.env"
    t212 = settings.agents_dir / "execution" / "secrets" / "t212.json"
    assert env.read_text() == f"ANTHROPIC_API_KEY={ANTHROPIC_KEY}\n"
    assert json.loads(t212.read_text()) == T212
    for path in (env, t212):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert not list(env.parent.glob(".tmp-*"))
    # each secret is read once, as the Mac's own identity, from the London region
    assert len(calls) == 3
    cmd = calls[0]
    assert cmd[:4] == ["/opt/homebrew/bin/oci", "secrets", "secret-bundle", "get-secret-bundle-by-name"]
    assert cmd[cmd.index("--vault-id") + 1] == VAULT
    assert cmd[cmd.index("--auth") + 1] == "api_key"
    assert cmd[cmd.index("--region") + 1] == "uk-london-1"
    assert cmd[cmd.index("--stage") + 1] == "CURRENT"


def test_an_agent_that_loses_broker_access_loses_its_secret(settings, reg, capsys):
    assert fetch.run(settings, reg, vault(GOOD)) == []
    t212 = settings.agents_dir / "execution" / "secrets" / "t212.json"
    assert t212.exists()
    demoted = registry.parse({**yaml.safe_load((ROOT / "config" / "agents.yaml").read_text()), "agents": [
        dict(a, broker=False, egress=[], permission_level=0) for a in yaml.safe_load((ROOT / "config" / "agents.yaml").read_text())["agents"]
    ]})
    # Revocation doesn't wait on Vault: it happens even when every fetch fails.
    fetch.run(settings, demoted, lambda cmd: Proc(1, b"", b"ConnectTimeout"))
    assert not t212.exists()
    err = capsys.readouterr().err
    assert "execution" in err and "demo-key" not in err


def test_one_broken_secret_does_not_stop_the_other(settings, reg, capsys):
    values = {k: v for k, v in GOOD.items() if k != fetch.T212_DEMO}  # Trading 212 secret not created yet
    problems = fetch.run(settings, reg, vault(values))
    assert len(problems) == 1 and "t212-demo-api" in problems[0] and "HTTP 404" in problems[0]
    assert (settings.appliance_dir / "secrets" / "litellm.env").exists()


def test_a_failed_fetch_keeps_the_last_good_copy(settings, reg):
    assert fetch.run(settings, reg, vault(GOOD)) == []
    env = settings.appliance_dir / "secrets" / "litellm.env"
    before = env.read_bytes()
    problems = fetch.run(settings, reg, lambda cmd: Proc(1, b"", b"ConnectTimeout"))
    assert len(problems) == 4  # Claude, Trading 212, and the Telegram token and chat ID
    assert env.read_bytes() == before


@pytest.mark.parametrize(
    "secret, value",
    [
        (fetch.ANTHROPIC, b"not-a-key"),
        (fetch.ANTHROPIC, ANTHROPIC_KEY.encode() + b"\nEXTRA=1"),
        (fetch.ANTHROPIC, b"\xff\xfe"),
        (fetch.T212_DEMO, b"not json"),
        (fetch.T212_DEMO, json.dumps({"api_key": "demo-key-1234567"}).encode()),
        (fetch.T212_DEMO, json.dumps(dict(T212, extra="x")).encode()),
        (fetch.T212_DEMO, json.dumps({"api_key": "short", "api_secret": "demo-secret-7654321"}).encode()),
        (fetch.T212_DEMO, json.dumps({"api_key": "a b c d e f g h", "api_secret": "x" * 20}).encode()),
    ],
)
def test_malformed_values_are_never_written_or_echoed(settings, reg, secret, value):
    problems = fetch.run(settings, reg, vault(dict(GOOD, **{secret: value})))
    assert len(problems) == 1 and secret in problems[0]
    for leak in (value.decode("latin-1"), "demo-key-1234567", ANTHROPIC_KEY):
        if len(leak) >= 8:
            assert leak not in problems[0], "a problem message must never contain a value"


@pytest.mark.parametrize(
    "stdout",
    [b"", b"[]", b'{"data": {}}',
     json.dumps({"data": {"secret-bundle-content": {"content-type": "TEXT", "content": "eA=="}}}).encode(),
     json.dumps({"data": {"secret-bundle-content": {"content-type": "BASE64", "content": "!!"}}}).encode(),
     json.dumps({"data": {"secret-bundle-content": {"content-type": "BASE64", "content": ""}}}).encode()],
)
def test_odd_vault_answers_fail_closed(settings, stdout):
    with pytest.raises(SecretError):
        fetch.fetch_secret(fetch.ANTHROPIC, settings, lambda cmd: Proc(0, stdout, b""))


def test_oversized_values_are_refused(settings):
    with pytest.raises(SecretError, match="oversized"):
        fetch.fetch_secret(fetch.ANTHROPIC, settings, lambda cmd: Proc(0, bundle(b"x" * 5000), b""))


# --- settings ------------------------------------------------------------------------

def good_settings(tmp_path) -> dict:
    return {"vault_id": VAULT, "region": "uk-london-1", "oci_config": "/Users/platform/.oci/config",
            "oci_bin": "/opt/homebrew/bin/oci", "appliance_dir": "/Users/platform/appliance",
            "agents_dir": "/Users/platform/agents", "registry": "/opt/agent-platform/config/agents.json",
            "monitoring_dir": "/Users/platform/monitoring"}


def test_settings_load(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(good_settings(tmp_path)))
    assert fetch.load_settings(path).vault_id == VAULT


@pytest.mark.parametrize(
    "change",
    [{"vault_id": "ocid" + "1.secret.oc1.uk-london-1." + "a" * 20}, {"vault_id": "vault"},
     {"region": "London"}, {"agents_dir": "agents"}, {"extra": 1}],
)
def test_bad_settings_are_refused(tmp_path, change):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(dict(good_settings(tmp_path), **change)))
    with pytest.raises(SecretError):
        fetch.load_settings(path)


def test_the_registry_loads_from_the_deployed_json(tmp_path):
    import yaml

    data = yaml.safe_load((ROOT / "config" / "agents.yaml").read_text())
    deployed = tmp_path / "agents.json"
    deployed.write_text(json.dumps(data, indent=4))
    assert registry.load(deployed) == registry.load(ROOT / "config" / "agents.yaml")


# --- the Mac's key ---------------------------------------------------------------------

def test_fingerprint_matches_openssl_md5_of_der():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    import hashlib

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = key.public_key()
    pem = pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    expected = ":".join(f"{b:02x}" for b in hashlib.md5(der).digest())
    assert fetch.fingerprint(pem) == expected
    with pytest.raises(SecretError):
        fetch.fingerprint("-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----\n")


def test_cli_fingerprint(tmp_path, capsys):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    path = tmp_path / "pub.pem"
    path.write_bytes(pem)
    assert fetch.main(["fingerprint", str(path)]) == 0
    assert capsys.readouterr().out.count(":") == 15


def test_module_imports_with_the_standard_library_only():
    # The Mac runs this with Homebrew's bare python3.12 -E -s (B30): no PyYAML, no cryptography.
    import subprocess
    import sys

    code = ("import sys, builtins; real = builtins.__import__\n"
            "def guard(name, *a, **k):\n"
            "    if name.split('.')[0] in {'yaml', 'cryptography'}: raise ImportError(name)\n"
            "    return real(name, *a, **k)\n"
            "builtins.__import__ = guard\n"
            "import agent_platform.secrets.fetch, agent_platform.identity.registry\n")
    subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT / "src")


def test_a_directory_others_can_open_is_refused(settings, reg):
    shared = settings.appliance_dir / "secrets"
    shared.mkdir(parents=True)
    shared.chmod(0o755)
    problems = fetch.run(settings, reg, vault(GOOD))
    assert len(problems) == 1 and "open to other accounts" in problems[0]
    assert not (shared / "litellm.env").exists()


# --- the Mac's own alert bot (B99) ------------------------------------------------------

def test_the_mac_telegram_secret_is_not_the_watchmans():
    assert fetch.MAC_TELEGRAM != fetch.WATCHMAN_TELEGRAM
    assert fetch.WATCHMAN_TELEGRAM not in fetch.ALLOWED_SECRETS
    watchman = (ROOT / "infra" / "oci" / "watchman" / "fetch-telegram-secret.sh").read_text()
    assert f"--secret-name {fetch.WATCHMAN_TELEGRAM}" in watchman
    assert fetch.MAC_TELEGRAM not in watchman


def test_alertmanager_gets_the_telegram_files_it_reads(settings, reg):
    assert fetch.run(settings, reg, vault(GOOD)) == []
    out = settings.monitoring_dir / "secrets" / "alertmanager"
    assert (out / "telegram_token").read_text() == TELEGRAM_TOKEN
    assert (out / "telegram_chat_id").read_text() == "-1001234567890"
    # readable by Alertmanager's own user inside the VM, writable by nobody else
    assert stat.S_IMODE((out / "telegram_token").stat().st_mode) == 0o644
    assert stat.S_IMODE(out.stat().st_mode) == 0o755
    config = yaml.safe_load((ROOT / "mac" / "monitoring" / "alertmanager.yml").read_text())
    [tg] = [r for r in config["receivers"] if r["name"] == "telegram"][0]["telegram_configs"]
    mount = "./secrets/alertmanager:/etc/alertmanager/secrets:ro"
    compose = yaml.safe_load((ROOT / "mac" / "monitoring" / "compose.yaml").read_text())
    assert mount in compose["services"]["alertmanager"]["volumes"]
    assert tg["bot_token_file"] == "/etc/alertmanager/secrets/telegram_token"
    assert tg["chat_id_file"] == "/etc/alertmanager/secrets/telegram_chat_id"


def test_a_numeric_chat_id_is_accepted(settings, reg):
    values = dict(GOOD, **{fetch.MAC_TELEGRAM: json.dumps({"token": TELEGRAM_TOKEN, "chat_id": 42}).encode()})
    assert fetch.run(settings, reg, vault(values)) == []
    assert (settings.monitoring_dir / "secrets" / "alertmanager" / "telegram_chat_id").read_text() == "42"


@pytest.mark.parametrize("value", [
    {"token": "not-a-token", "chat_id": "1"},
    {"token": TELEGRAM_TOKEN, "chat_id": "@channel"},
    {"token": TELEGRAM_TOKEN, "chat_id": True},
    {"token": TELEGRAM_TOKEN},
])
def test_a_malformed_telegram_secret_is_never_written(settings, reg, value, capsys):
    values = dict(GOOD, **{fetch.MAC_TELEGRAM: json.dumps(value).encode()})
    problems = fetch.run(settings, reg, vault(values))
    assert len(problems) == 2 and all(fetch.MAC_TELEGRAM in p for p in problems)
    assert not (settings.monitoring_dir / "secrets" / "alertmanager" / "telegram_token").exists()
    assert TELEGRAM_TOKEN not in " ".join(problems) + capsys.readouterr().err


def test_a_writable_alertmanager_directory_is_refused(settings, reg):
    shared = settings.monitoring_dir / "secrets" / "alertmanager"
    shared.mkdir(parents=True)
    shared.chmod(0o777)
    problems = fetch.run(settings, reg, vault(GOOD))
    assert len(problems) == 2 and all("writable by other accounts" in p for p in problems)


def test_each_log_line_says_when(tmp_path, capsys, monkeypatch):
    """The log keeps old runs: without a time, an old failure above a success looks new."""
    path = tmp_path / "s.json"
    path.write_text(json.dumps(dict(good_settings(tmp_path), vault_id="vault")))
    assert fetch.main(["run", "--settings", str(path)]) == 1
    assert re.match(r"\d{4}-\d\d-\d\dT[\d:]{8}\+00:00 FAIL  settings: vault_id", capsys.readouterr().err)

    path.write_text(json.dumps(good_settings(tmp_path)))
    monkeypatch.setattr(fetch.registry_mod, "load", lambda _: None)
    monkeypatch.setattr(fetch, "run", lambda *_: [])
    monkeypatch.setattr(fetch, "plan", lambda *_: [1, 2, 3, 4])
    assert fetch.main(["run", "--settings", str(path)]) == 0
    assert re.match(r"\d{4}-\d\d-\d\dT[\d:]{8}\+00:00 Delivered 4 secret file\(s\)\.$", capsys.readouterr().out.strip())
