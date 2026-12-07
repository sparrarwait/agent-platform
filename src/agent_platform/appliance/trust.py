"""Write the appliance's trust directory: today's intermediate, its endorsement, and
Envoy's own one-hour server certificate (decisions B46, B49).

Envoy only gets the intermediate after its endorsement by the Secure Enclave root has been
checked here, so a forged intermediate never becomes a trust anchor.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.identity.ca import Issuer, check_endorsement, issue_system


def write_trust_dir(issuer: Issuer, root_public: ec.EllipticCurvePublicKey, out: Path, now: datetime) -> None:
    check_endorsement(issuer.endorsement, root_public, issuer.intermediate_cert, now)
    out.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = issue_system(issuer, "appliance", key.public_key(), now)
    pem = serialization.Encoding.PEM
    files = {
        "intermediate.pem": issuer.intermediate_cert.public_bytes(pem),
        "endorsement.json": issuer.endorsement.to_json().encode(),
        "appliance.pem": cert.public_bytes(pem),
        "appliance.key": key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
    }
    for name, data in files.items():
        path = out / name
        fd = os.open(path.with_suffix(path.suffix + ".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(path.with_suffix(path.suffix + ".tmp"), path)
