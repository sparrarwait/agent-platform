"""Write the appliance's trust directory: today's intermediate, its endorsement, and
Envoy's own one-hour server certificate (decisions B46, B49, B82).

Envoy only gets the intermediate after its endorsement by the Secure Enclave root has been
checked here, so a forged intermediate never becomes a trust anchor.

Each refresh writes a complete new set into its own directory, then atomically repoints
the `current` symlink at it, so Envoy never sees a new certificate with an old key. The
two newest sets are kept; older ones are removed.
"""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.identity.ca import Issuer, check_endorsement, issue_system

CURRENT = "current"
KEEP = 2
FILES = ("intermediate.pem", "endorsement.json", "appliance.pem", "appliance.key")


def write_trust_dir(issuer: Issuer, root_public: ec.EllipticCurvePublicKey, out: Path, now: datetime) -> Path:
    """Write a fresh set and point `out/current` at it. Returns the new set's directory."""
    check_endorsement(issuer.endorsement, root_public, issuer.intermediate_cert, now)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    if out.is_symlink():
        raise OSError(f"{out} must be a real directory")
    key = ec.generate_private_key(ec.SECP384R1())  # software key: P-384 (B105)
    cert = issue_system(issuer, "appliance", key.public_key(), now)
    pem = serialization.Encoding.PEM
    files = {
        "intermediate.pem": issuer.intermediate_cert.public_bytes(pem),
        "endorsement.json": issuer.endorsement.to_json().encode(),
        "appliance.pem": cert.public_bytes(pem),
        "appliance.key": key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
    }
    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    target = out / f"set-{stamp}"
    target.mkdir(mode=0o700)
    for name, data in files.items():
        fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    # Relative link, so it resolves the same inside the Envoy container.
    tmp_link = out / f".{CURRENT}-{stamp}"
    os.symlink(target.name, tmp_link)
    os.replace(tmp_link, out / CURRENT)
    _prune(out)
    return target


def _prune(out: Path) -> None:
    sets = sorted(p for p in out.iterdir() if p.name.startswith("set-") and p.is_dir() and not p.is_symlink())
    live = (out / CURRENT).resolve()
    for old in sets[:-KEEP]:
        if old.resolve() != live:
            shutil.rmtree(old)
