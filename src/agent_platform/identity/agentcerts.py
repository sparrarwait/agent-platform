"""How a running agent gets its one-hour certificate (decisions B6, B46, B150).

Each agent container has two directories of its own, shared with the Mac:

    <agents>/<name>/identity/request/   the agent writes its public key here (key.pub.pem)
    <agents>/<name>/identity/issued/    the issuer writes identity.json here; read-only to the agent

The private key is made inside the container, in memory-backed storage, and never leaves it.
Being able to write in an agent's request directory is what makes a program that agent, so
each directory is mounted into that one container and no other.

The issuer looks every few seconds. It signs a new key at once, and otherwise renews each
certificate every 20 minutes and whenever the day's intermediate changes. The certificate and
the CA the agent must trust travel in one file, so they can never be a mismatched pair.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.identity.ca import IdentityError, Issuer, spki_sha256

REQUEST = "key.pub.pem"
ISSUED = "identity.json"
RENEW_AFTER = timedelta(minutes=20)
MAX_KEY_BYTES = 1024


def read_key(path: Path) -> ec.EllipticCurvePublicKey:
    """The agent's public key. The agent controls this directory, so trust nothing about the file."""
    try:
        # Not a link: the container could point one at any file the issuer can read.
        # Not blocking: it could be a pipe with nobody writing to it.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise IdentityError(f"cannot read the key: {type(exc).__name__}") from exc
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise IdentityError("the key is not a plain file")
        data = fh.read(MAX_KEY_BYTES + 1)
    if len(data) > MAX_KEY_BYTES:
        raise IdentityError("the key file is too big")
    try:
        key = serialization.load_pem_public_key(data)
    except ValueError as exc:
        raise IdentityError("the key is not a PEM public key") from exc
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise IdentityError("the key is not an EC key")
    return key


@dataclass
class AgentCertificates:
    agents_dir: Path
    # name -> (the agent's key, the intermediate's key, when it was issued)
    issued: dict[str, tuple[str, str, datetime]] = field(default_factory=dict)

    def refresh(self, issuer: Issuer, now: datetime) -> tuple[list[str], list[str]]:
        """Issue what is due. Returns the agents served and the problems, one agent never stopping another."""
        served, problems = [], []
        for name in sorted(issuer.registry.agents):
            if issuer.registry.get(name) is None:  # switched off (B165)
                self.issued.pop(name, None)  # so that switching it on again is answered at once
                continue
            request = self.agents_dir / name / "identity" / "request" / REQUEST
            if not os.path.lexists(request):
                continue
            try:
                key = read_key(request)
                state = (spki_sha256(key), spki_sha256(issuer.intermediate.public_key()))
                last = self.issued.get(name)
                if last and last[:2] == state and now - last[2] < RENEW_AFTER:
                    continue
                self._write(name, issuer.issue(name, key, now), issuer.intermediate_cert)
                self.issued[name] = (*state, now)
                served.append(name)
            except (IdentityError, OSError) as exc:
                problems.append(f"{name}: {exc if isinstance(exc, IdentityError) else type(exc).__name__}")
        return served, problems

    def _write(self, name: str, cert: x509.Certificate, ca: x509.Certificate) -> None:
        out = self.agents_dir / name / "identity" / "issued"
        pem = serialization.Encoding.PEM
        data = json.dumps({"certificate": cert.public_bytes(pem).decode(), "ca": ca.public_bytes(pem).decode()})
        fd, tmp = tempfile.mkstemp(dir=out, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as fh:
                os.fchmod(fh.fileno(), 0o644)  # certificates are public; the key is not here
                fh.write(data)
            os.replace(tmp, out / ISSUED)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
