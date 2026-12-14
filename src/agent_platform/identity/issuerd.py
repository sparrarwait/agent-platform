"""The issuer daemon: keeps the appliance's trust directory fresh (decisions B46, B82, B83).

Runs as the platform account from the root-owned runtime environment (B81):

    python -m agent_platform.identity.issuerd \\
        --helper /opt/agent-platform/bin/se-sign --key /Users/platform/identity/root.key \\
        --root-pub /opt/agent-platform/identity/root.pub \\
        --registry /opt/agent-platform/config/agents.json \\
        --trust-dir /Users/platform/appliance/trust

Every refresh (20 minutes by default) it writes Envoy a new one-hour server certificate
and repoints `trust/current`. About two hours before the day's intermediate expires,
and at every start (after a power cut too), it makes a new intermediate key and has the
Secure Enclave root endorse it. The intermediate key only ever exists in this process's
memory: a restart simply makes a new one.

Before asking the Secure Enclave for anything it checks that the enclave's key is the
pinned root, so a swapped key file cannot quietly become the platform's root of trust.

With --textfile-dir, every successful refresh leaves certificate times for node exporter
(B101), so the Mac alerts if certificates stop rotating (B99).
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.appliance.trust import write_trust_dir
from agent_platform.host import textfile
from agent_platform.identity import registry as registry_mod
from agent_platform.identity.ca import IdentityError, Issuer, SecureEnclaveSigner, Signer, spki_sha256

RENEW_BEFORE = timedelta(hours=2)
REFRESH = timedelta(minutes=20)
RETRY = timedelta(minutes=1)


def load_pinned_root(path: Path) -> ec.EllipticCurvePublicKey:
    key = serialization.load_pem_public_key(path.read_bytes())
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        raise IdentityError("the pinned root must be a P-256 public key")
    return key


@dataclass
class Daemon:
    root: Signer
    pinned_root: ec.EllipticCurvePublicKey
    load_registry: Callable[[], registry_mod.Registry]
    trust_dir: Path
    issuer: Issuer | None = field(default=None)

    def needs_new_intermediate(self, now: datetime) -> bool:
        return self.issuer is None or now >= self.issuer.intermediate_cert.not_valid_after_utc - RENEW_BEFORE

    def step(self, now: datetime) -> Path:
        if self.needs_new_intermediate(now):
            if spki_sha256(self.root.public_key()) != spki_sha256(self.pinned_root):
                raise IdentityError("the Secure Enclave key is not the pinned root; refusing to endorse")
            self.issuer = Issuer.start(self.root, self.load_registry(), now)
        assert self.issuer is not None
        return write_trust_dir(self.issuer, self.pinned_root, self.trust_dir, now)


def record(directory: Path, target: Path, daemon: Daemon, now: datetime) -> None:
    """Certificate times for Prometheus, as timestamps (B101)."""
    assert daemon.issuer is not None
    server = x509.load_pem_x509_certificate((target / "appliance.pem").read_bytes())
    textfile.write(directory, "issuer.prom", [
        textfile.Gauge("platform_issuer_last_success_timestamp_seconds",
                       "When the issuer last wrote a complete trust set.", now.timestamp()),
        textfile.Gauge("platform_certificate_newest_issued_timestamp_seconds",
                       "Start of validity of the newest certificate of each kind.",
                       server.not_valid_before_utc.timestamp(), {"kind": "appliance"}),
        textfile.Gauge("platform_certificate_not_after_timestamp_seconds",
                       "When the current certificate of each kind expires.",
                       server.not_valid_after_utc.timestamp(), {"kind": "appliance"}),
        textfile.Gauge("platform_certificate_not_after_timestamp_seconds",
                       "When the current certificate of each kind expires.",
                       daemon.issuer.intermediate_cert.not_valid_after_utc.timestamp(), {"kind": "intermediate"}),
    ])


def serve(daemon: Daemon, *, once: bool = False, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
          sleep: Callable[[float], None] = time.sleep, log: Callable[[str], None] = print,
          textfile_dir: Path | None = None) -> int:
    while True:
        try:
            now = clock()
            target = daemon.step(now)
            log(f"trust set {target.name} is current")
            if textfile_dir is not None:
                try:
                    record(textfile_dir, target, daemon, now)
                except (OSError, ValueError) as exc:
                    log(f"textfile not written: {type(exc).__name__}: {exc}")
            wait = REFRESH
            ok = True
        except Exception as exc:  # noqa: BLE001 - keep serving; Envoy keeps the last good set
            log(f"refresh failed: {type(exc).__name__}: {exc}")
            wait = RETRY
            ok = False
        if once:
            return 0 if ok else 1
        sleep(wait.total_seconds())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.identity.issuerd", description=__doc__.splitlines()[0])
    parser.add_argument("--helper", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--root-pub", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--trust-dir", type=Path, required=True)
    parser.add_argument("--once", action="store_true", help="refresh once and exit")
    parser.add_argument("--textfile-dir", type=Path, default=None, help="node exporter's textfile directory")
    args = parser.parse_args(argv)
    daemon = Daemon(
        root=SecureEnclaveSigner(args.helper, args.key),
        pinned_root=load_pinned_root(args.root_pub),
        load_registry=lambda: registry_mod.load(args.registry),
        trust_dir=args.trust_dir,
    )
    return serve(daemon, once=args.once, log=lambda m: print(m, flush=True), textfile_dir=args.textfile_dir)


if __name__ == "__main__":
    sys.exit(main())
