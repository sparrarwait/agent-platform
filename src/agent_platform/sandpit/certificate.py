"""Ask the sandpit's issuer for one agent's certificate, by hand, and show what comes back (B419).

    python -m agent_platform.sandpit.certificate --out ~/sandpit news

It does what an agent does when it starts: makes a key, hands over the public half and waits.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.identity.agentcerts import ISSUED, REQUEST


def ask(out: Path, agent: str, wait: float = 20.0, sleep: Callable[[float], None] = time.sleep) -> str:
    identity = out / "agents" / agent / "identity"
    if not identity.is_dir():
        return f"There is no agent called {agent}."
    key = ec.generate_private_key(ec.SECP384R1())
    public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    issued = identity / "issued" / ISSUED
    (identity / "request" / REQUEST).write_bytes(public)
    for _ in range(int(wait)):
        if issued.exists():
            cert = x509.load_pem_x509_certificate(json.loads(issued.read_text())["certificate"].encode())
            if cert.public_key() == key.public_key():  # not the one left from the last time it was asked
                names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                return "\n".join([
                    f"Who it says you are: {names.get_values_for_type(x509.UniformResourceIdentifier)[0]}",
                    f"Signed by:           {cert.issuer.rfc4514_string()}",
                    f"Good from:           {cert.not_valid_before_utc:%d %b %H:%M} UTC",
                    f"Stops working:       {cert.not_valid_after_utc:%d %b %H:%M} UTC",
                ])
        sleep(1)
    return f"No certificate for {agent}. An agent that is switched off gets none. Is the sandpit running?"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.sandpit.certificate", description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("agent")
    args = parser.parse_args(argv)
    print(ask(args.out, args.agent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
