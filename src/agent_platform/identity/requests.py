"""Signed requests between agents and platform services (decision B6).

Mutual TLS through Envoy proves identity on the network. For calls that do not pass through
Envoy (for example an agent writing to the journal service over a local socket), the agent
signs each request with its certificate's key:

    signature over: method, path, SHA-256 of the body, timestamp, nonce

The verifier refuses requests that are unsigned, signed by an unknown or revoked agent,
outside a 60-second window, or replayed (the nonce was seen before).
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.identity.ca import IdentityError, TrustBundle, verify_certificate
from agent_platform.identity.registry import Agent, Registry

MAX_SKEW = timedelta(seconds=60)
MAX_NONCES = 100_000


def _material(method: str, path: str, body: bytes, timestamp: str, nonce: str) -> bytes:
    return "\n".join(
        ["agent-platform-request-v1", method.upper(), path, hashlib.sha256(body).hexdigest(), timestamp, nonce]
    ).encode()


def sign_request(
    key: ec.EllipticCurvePrivateKey, cert: x509.Certificate,
    method: str, path: str, body: bytes, now: datetime, nonce: str | None = None,
) -> str:
    """Return the value for an `X-Agent-Signature` header."""
    nonce = nonce or secrets.token_urlsafe(18)
    timestamp = now.isoformat(timespec="seconds")
    signature = key.sign(_material(method, path, body, timestamp, nonce), ec.ECDSA(hashes.SHA256()))
    return json.dumps({
        "cert": cert.public_bytes(serialization.Encoding.PEM).decode(),
        "ts": timestamp,
        "nonce": nonce,
        "sig": base64.b64encode(signature).decode(),
    })


@dataclass
class RequestVerifier:
    trust: TrustBundle
    registry: Registry
    _seen: OrderedDict[str, datetime] = field(default_factory=OrderedDict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def verify(self, header: str | None, method: str, path: str, body: bytes, now: datetime) -> Agent:
        if not header:
            raise IdentityError("request is not signed")
        try:
            data = json.loads(header)
            cert = x509.load_pem_x509_certificate(data["cert"].encode())
            timestamp, nonce = str(data["ts"]), str(data["nonce"])
            signature = base64.b64decode(data["sig"], validate=True)
            sent = datetime.fromisoformat(timestamp)
        except (ValueError, KeyError, TypeError) as exc:
            raise IdentityError("malformed request signature") from exc
        if sent.tzinfo is None or abs(now - sent) > MAX_SKEW:
            raise IdentityError("request timestamp is outside the allowed window")
        if not 16 <= len(nonce) <= 64:
            raise IdentityError("bad nonce")

        agent = verify_certificate(cert, self.trust, self.registry, now)
        key = cert.public_key()
        if not isinstance(key, ec.EllipticCurvePublicKey):
            raise IdentityError("certificate key is not EC")
        try:
            key.verify(signature, _material(method, path, body, timestamp, nonce), ec.ECDSA(hashes.SHA256()))
        except InvalidSignature as exc:
            raise IdentityError("request signature does not match") from exc

        replay_key = f"{agent.name}:{nonce}"
        with self._lock:
            cutoff = now - 2 * MAX_SKEW
            while self._seen and next(iter(self._seen.values())) < cutoff:
                self._seen.popitem(last=False)
            if replay_key in self._seen:
                raise IdentityError("replayed request")
            if len(self._seen) >= MAX_NONCES:
                raise IdentityError("too many requests in the window")  # fail closed under flood
            self._seen[replay_key] = now
        return agent
