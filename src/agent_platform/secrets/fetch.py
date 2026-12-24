"""Fetch the Mac's runtime secrets from OCI Vault and hand each to its one consumer.

Decisions B59 and B80. The platform account runs this at boot and daily, as the Mac's own
Vault identity (B61): an API-key-only OCI user whose RSA key the Mac generated itself.
It may read exactly five secret bundles. Three are delivered to files:

    anthropic-platform  ->  <appliance>/secrets/litellm.env  (ANTHROPIC_API_KEY=...)
    t212-demo-api       ->  <agents>/<name>/secrets/t212.json  for each broker agent
                            that the registry lets reach demo.trading212.com, or
                            <appliance>/secrets/broker/key.json for Envoy instead, once
                            the registry's broker_gateway is live (B163)
    mac-telegram-alerts ->  <monitoring>/secrets/alertmanager/telegram_token and
                            telegram_chat_id, for the Mac's own alert bot (B99)

The other two are never written to disk. agent_platform.reporting.check reads
reporting-db-reader (B144) and agent_platform.reporting.prices reads tiingo-api (B146) from
Vault each time they run.

The Telegram files are the one exception to mode 0600: Alertmanager reads them inside the
Colima VM as its own container user, so they are 0644 in a 0755 directory, like the
Grafana password beside them. The platform account's home is 0700, so no other macOS
account can reach them, and the token can only post to Chris's alert chat.

Agents never talk to Vault: the fetch runs on the host, outside the agents' network, so
there is no Vault route in the appliance's egress rules. Every value is checked for shape
before it is written, files are written atomically with mode 0600 in 0700 directories,
and no value is ever printed or logged. If Vault cannot be reached (say, the Wi-Fi is
still coming back after a power cut) the last good copies stay and the run exits non-zero
so the next run, and the attestation, notice.

Standard library only; Vault is read with the OCI CLI from Homebrew.

    python -m agent_platform.secrets.fetch run --settings ~/.oci/platform-secrets.json
    python -m agent_platform.secrets.fetch fingerprint ~/.oci/oci_api_key_public.pem
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agent_platform.host import runs
from agent_platform.identity import registry as registry_mod

ANTHROPIC = "anthropic-platform"
T212_DEMO = "t212-demo-api"
T212_DEMO_HOST = "demo.trading212.com"
# Secret names this code may ever ask for. A live Trading 212 secret is deliberately absent
# (B61): it needs its own decision before any code path can fetch it.
MAC_TELEGRAM = "mac-telegram-alerts"
REPORTING_READER = "reporting-db-reader"
TIINGO = "tiingo-api"
# The watchman's bot (infra/oci/watchman). The Mac must never use it: if both hosts shared
# one bot, a single leaked token or revoked bot would silence both sides (B99).
WATCHMAN_TELEGRAM = "telegram-alerts"
ALLOWED_SECRETS = frozenset({ANTHROPIC, T212_DEMO, MAC_TELEGRAM, REPORTING_READER, TIINGO})
# A vault's OCID has one part more than most: after the region come a vault prefix and a unique ID.
VAULT_OCID = re.compile(r"ocid1\.vault\.oc1\.[a-z0-9-]+\.[a-z0-9]+\.[a-z0-9]+")
REGION = re.compile(r"^[a-z]{2}-[a-z]+-[0-9]$")
ANTHROPIC_KEY = re.compile(r"^sk-ant-[A-Za-z0-9_-]{20,200}$")
T212_FIELD = re.compile(r"^[A-Za-z0-9_\-+/=.]{8,256}$")
TELEGRAM_TOKEN = re.compile(r"^[0-9]{5,15}:[A-Za-z0-9_-]{30,64}$")
TELEGRAM_CHAT = re.compile(r"^-?[0-9]{1,20}$")
MAX_SECRET_BYTES = 4096
BROKER_KEY_NAME = "trading212_demo"  # agent_platform.appliance.render asks Envoy for it by this name


class SecretError(Exception):
    """A secret could not be fetched or has the wrong shape. Messages never contain values."""

    @property
    def reason(self) -> str:
        return str(self.args[0]) if self.args else type(self).__name__


@dataclass(frozen=True)
class Settings:
    vault_id: str
    region: str
    oci_config: Path
    oci_bin: Path
    appliance_dir: Path
    agents_dir: Path
    registry: Path
    monitoring_dir: Path


@dataclass(frozen=True)
class Delivery:
    bundle: str  # the Vault bundle's name, never its value
    path: Path
    render: Callable[[bytes], bytes]
    vm_readable: bool = False  # read inside Colima by a container's own user (see above)


@dataclass(frozen=True)
class Proc:
    returncode: int
    stdout: bytes
    stderr: bytes


Runner = Callable[[Sequence[str]], Proc]


def load_settings(path: str | Path) -> Settings:
    data = json.loads(Path(path).read_text())
    keys = {"vault_id", "region", "oci_config", "oci_bin", "appliance_dir", "agents_dir", "registry", "monitoring_dir"}
    if not isinstance(data, dict) or set(data) != keys:
        raise SecretError(f"settings need exactly: {sorted(keys)}")
    if not isinstance(data["vault_id"], str) or not VAULT_OCID.fullmatch(data["vault_id"]):
        raise SecretError("vault_id must be a vault OCID")
    if not isinstance(data["region"], str) or not REGION.match(data["region"]):
        raise SecretError("region must look like uk-london-1")
    paths = {k: Path(data[k]) for k in keys - {"vault_id", "region"}}
    if not all(p.is_absolute() for p in paths.values()):
        raise SecretError("every path in the settings must be absolute")
    return Settings(data["vault_id"], data["region"], **paths)


# --- shape checks: each returns the exact bytes to write -----------------------------

def render_litellm_env(value: bytes) -> bytes:
    key = value.decode("ascii", "strict").strip()
    if not ANTHROPIC_KEY.match(key):
        raise SecretError(f"{ANTHROPIC} does not look like an Anthropic API key")
    return f"ANTHROPIC_API_KEY={key}\n".encode()


def render_t212(value: bytes) -> bytes:
    try:
        data = json.loads(value)
    except ValueError:
        raise SecretError(f"{T212_DEMO} is not JSON") from None
    if not isinstance(data, dict) or set(data) != {"api_key", "api_secret"}:
        raise SecretError(f"{T212_DEMO} must be a JSON object with exactly api_key and api_secret")
    if not all(isinstance(v, str) and T212_FIELD.match(v) for v in data.values()):
        raise SecretError(f"{T212_DEMO} fields have the wrong shape")
    return (json.dumps(data, sort_keys=True) + "\n").encode()


def render_t212_for_envoy(value: bytes) -> bytes:
    """The same key as the header Trading 212 expects, in the form Envoy reads secrets (B163)."""
    key = json.loads(render_t212(value))
    header = "Basic " + base64.b64encode(f"{key['api_key']}:{key['api_secret']}".encode()).decode()
    return json.dumps({"resources": [{
        "@type": "type.googleapis.com/envoy.extensions.transport_sockets.tls.v3.Secret",
        "name": BROKER_KEY_NAME,
        "generic_secret": {"secret": {"inline_string": header}},
    }]}).encode()


def _telegram(value: bytes) -> dict[str, str]:
    """The same shape as the watchman's secret: {"token": "...", "chat_id": "..."}."""
    try:
        data = json.loads(value)
    except ValueError:
        raise SecretError(f"{MAC_TELEGRAM} is not JSON") from None
    if not isinstance(data, dict) or set(data) != {"token", "chat_id"}:
        raise SecretError(f"{MAC_TELEGRAM} must be a JSON object with exactly token and chat_id")
    token, chat = data["token"], data["chat_id"]
    if isinstance(chat, int) and not isinstance(chat, bool):
        chat = str(chat)
    if not isinstance(token, str) or not TELEGRAM_TOKEN.match(token):
        raise SecretError(f"{MAC_TELEGRAM}: token does not look like a Telegram bot token")
    if not isinstance(chat, str) or not TELEGRAM_CHAT.match(chat):
        raise SecretError(f"{MAC_TELEGRAM}: chat_id must be a number")
    return {"token": token, "chat_id": chat}


def render_telegram_token(value: bytes) -> bytes:
    return _telegram(value)["token"].encode()


def render_telegram_chat_id(value: bytes) -> bytes:
    return _telegram(value)["chat_id"].encode()


# --- who gets what -------------------------------------------------------------------

def _envoy_key(settings: Settings) -> Path:
    return settings.appliance_dir / "secrets" / "broker" / "key.json"


def plan(settings: Settings, reg: registry_mod.Registry) -> list[Delivery]:
    alertmanager = settings.monitoring_dir / "secrets" / "alertmanager"
    deliveries = [
        Delivery(ANTHROPIC, settings.appliance_dir / "secrets" / "litellm.env", render_litellm_env),
        Delivery(MAC_TELEGRAM, alertmanager / "telegram_token", render_telegram_token, vm_readable=True),
        Delivery(MAC_TELEGRAM, alertmanager / "telegram_chat_id", render_telegram_chat_id, vm_readable=True),
    ]
    if reg.broker_gateway.live:
        # The gateway holds the key, so no agent does; revoke_stale takes the agent's copy away.
        return [*deliveries, Delivery(T212_DEMO, _envoy_key(settings), render_t212_for_envoy)]
    for agent in sorted(reg.agents.values(), key=lambda a: a.name):
        if agent.broker and T212_DEMO_HOST in agent.egress:
            deliveries.append(Delivery(T212_DEMO, settings.agents_dir / agent.name / "secrets" / "t212.json", render_t212))
    return deliveries


# --- Vault ---------------------------------------------------------------------------

def run_command(cmd: Sequence[str]) -> Proc:
    try:
        done = subprocess.run(list(cmd), capture_output=True, timeout=60, check=False)  # noqa: S603 - fixed argv
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Proc(127, b"", type(exc).__name__.encode())
    return Proc(done.returncode, done.stdout, done.stderr)


def fetch_secret(bundle: str, settings: Settings, runner: Runner = run_command) -> bytes:
    if bundle not in ALLOWED_SECRETS:
        raise SecretError(f"refusing to fetch an unlisted secret: {bundle!r}")
    cmd = [
        str(settings.oci_bin), "secrets", "secret-bundle", "get-secret-bundle-by-name",
        "--secret-name", bundle, "--vault-id", settings.vault_id,
        "--stage", "CURRENT",
        "--config-file", str(settings.oci_config), "--profile", "DEFAULT",
        "--region", settings.region, "--auth", "api_key",
        "--output", "json",
    ]
    proc = runner(cmd)
    if proc.returncode != 0:
        # The CLI's error names the service status, never the secret value.
        status = re.search(rb'"status":\s*(\d{3})', proc.stderr)
        raise SecretError(f"could not read {bundle} (exit {proc.returncode}"
                          f"{', HTTP ' + status.group(1).decode() if status else ''})")
    try:
        content = json.loads(proc.stdout)["data"]["secret-bundle-content"]
        if content.get("content-type") != "BASE64":
            raise SecretError(f"{bundle}: unexpected content type")
        value = base64.b64decode(content["content"], validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise SecretError(f"{bundle}: unexpected answer from Vault") from None
    if not value or len(value) > MAX_SECRET_BYTES:
        raise SecretError(f"{bundle}: empty or oversized")
    return value


# --- files ---------------------------------------------------------------------------

def write_private(path: Path, data: bytes, vm_readable: bool = False) -> None:
    """Write atomically with mode 0600, in a directory only the owner can open.

    vm_readable files are 0644 in a directory nobody else may write to (module docstring).
    """
    path.parent.mkdir(mode=0o755 if vm_readable else 0o700, parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.parent.stat().st_mode)
    if vm_readable and mode & 0o022:
        raise SecretError(f"{path.parent} is writable by other accounts; make it 0755 first")
    if not vm_readable and mode & 0o077:
        # Never loosen or silently fix: a directory others can open means someone changed it.
        raise SecretError(f"{path.parent} is open to other accounts; make it 0700 first")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, 0o644 if vm_readable else 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def revoke_stale(settings: Settings, planned: list[Delivery]) -> list[str]:
    """Delete Trading 212 secret files the registry no longer plans (B47: removal revokes).

    Returns who held them: agents, or the gateway (B163). Only names are reported, never contents.
    """
    keep = {d.path for d in planned}
    removed = []
    if _envoy_key(settings) not in keep and _envoy_key(settings).exists():
        _envoy_key(settings).unlink()
        removed.append("the gateway")
    if not settings.agents_dir.is_dir():
        return removed
    for path in sorted(settings.agents_dir.glob("*/secrets/t212.json")):
        if path not in keep:
            path.unlink()
            removed.append(path.parent.parent.name)
    return removed


def run(settings: Settings, reg: registry_mod.Registry, runner: Runner = run_command) -> list[str]:
    """Deliver every planned secret. Returns the problems; an empty list means all delivered.

    Each secret is fetched once and checked before anything is written, and one failure
    does not stop the others, so a broken Trading 212 secret never takes Claude down.
    """
    problems: list[str] = []
    fetched: dict[str, bytes] = {}
    deliveries = plan(settings, reg)
    # Revoke first, and even if Vault is unreachable: a lost permission never waits on a fetch.
    for holder in revoke_stale(settings, deliveries):
        print(f"Removed the Trading 212 secret from {holder}: no longer allowed.", file=sys.stderr)
    for delivery in deliveries:
        try:
            if delivery.bundle not in fetched:
                fetched[delivery.bundle] = fetch_secret(delivery.bundle, settings, runner)
            write_private(delivery.path, delivery.render(fetched[delivery.bundle]), delivery.vm_readable)
        except (SecretError, UnicodeDecodeError, OSError) as exc:
            # Messages are built from the bundle name, the path and the error class only.
            reason = exc.reason if isinstance(exc, SecretError) else type(exc).__name__
            problems.append(f"{delivery.bundle} -> {delivery.path}: {reason}")
    return problems


# --- the Mac's API key ---------------------------------------------------------------

def fingerprint(public_pem: str) -> str:
    """OCI's API key fingerprint: MD5 of the DER public key, as colon-separated hex."""
    m = re.fullmatch(r"\s*-----BEGIN PUBLIC KEY-----\s*([A-Za-z0-9+/=\s]+?)\s*-----END PUBLIC KEY-----\s*", public_pem)
    if not m:
        raise SecretError("expected a PEM public key")
    der = base64.b64decode("".join(m.group(1).split()), validate=True)
    digest = hashlib.md5(der, usedforsecurity=False).hexdigest()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.secrets.fetch", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="fetch every secret and deliver it")
    p_run.add_argument("--settings", required=True, type=Path)
    p_fp = sub.add_parser("fingerprint", help="print the OCI fingerprint of a PEM public key")
    p_fp.add_argument("public_key", type=Path)
    args = parser.parse_args(argv)
    if args.command == "fingerprint":
        print(fingerprint(args.public_key.read_text()))
        return 0
    os.umask(0o077)
    try:
        settings = load_settings(args.settings)
    except (SecretError, OSError, ValueError) as exc:
        reason = exc.reason if isinstance(exc, SecretError) else type(exc).__name__
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} FAIL  settings: {reason}", file=sys.stderr)
        return 1
    problems = run(settings, registry_mod.load(settings.registry))
    at = datetime.now(UTC).isoformat(timespec="seconds")  # the log keeps old runs, so say when
    for problem in problems:
        print(f"{at} FAIL  {problem}", file=sys.stderr)
    if not problems:
        print(f"{at} Delivered {len(plan(settings, registry_mod.load(settings.registry)))} secret file(s).")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(runs.measured("secrets", main))
