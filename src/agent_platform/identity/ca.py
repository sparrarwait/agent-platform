"""Agent certificates rooted in the Mac's Secure Enclave (decision B6).

Three layers:

1. **Root**: a P-256 key inside the Secure Enclave. It never leaves the chip. Its only job
   is to sign a short *endorsement* of the day's intermediate key. (The Secure Enclave can
   sign bytes but cannot drive an X.509 library, so the root endorses rather than issuing
   a certificate.)
2. **Intermediate**: a software P-384 key held only in the issuer's memory, with a
   self-signed CA certificate valid for 24 hours. Envoy uses this certificate as its trust
   anchor for mutual TLS, and it is only loaded after its endorsement checks out.
3. **Agent certificates**: one hour, one SPIFFE ID each, for a key the agent generated.

Every check fails closed: anything unexpected raises IdentityError.
"""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from agent_platform.identity.registry import Agent, Registry

INTERMEDIATE_LIFETIME = timedelta(hours=24)
CLOCK_SKEW = timedelta(seconds=60)
# Certificates signed by the P-384 intermediate use SHA-384, the hash that matches the curve.
CERT_HASH = hashes.SHA384()


class IdentityError(Exception):
    """A certificate, endorsement or request failed verification."""


class Signer(Protocol):
    def public_key(self) -> ec.EllipticCurvePublicKey: ...

    def sign(self, data: bytes) -> bytes:
        """Return a DER-encoded ECDSA P-256 / SHA-256 signature over data."""
        ...


class SoftwareSigner:
    """An in-memory key. Used for the intermediate, and for the root in tests only."""

    def __init__(self, key: ec.EllipticCurvePrivateKey | None = None) -> None:
        # Software keys use P-384 (B105). Only the Secure Enclave root is P-256, the one
        # curve the chip supports.
        self.key = key or ec.generate_private_key(ec.SECP384R1())

    def public_key(self) -> ec.EllipticCurvePublicKey:
        return self.key.public_key()

    def sign(self, data: bytes) -> bytes:
        return self.key.sign(data, ec.ECDSA(hashes.SHA256()))


class SecureEnclaveSigner:
    """The root key, through the small Swift helper in mac/identity/se-sign.swift.

    The helper's key file holds the Secure Enclave's encrypted handle for the key, which
    only this Mac's Secure Enclave can use; copying the file elsewhere gives nothing.
    """

    def __init__(self, helper: Path, key_file: Path) -> None:
        self.helper, self.key_file = helper, key_file

    def _run(self, *args: str, data: bytes = b"") -> bytes:
        proc = subprocess.run(  # noqa: S603 - fixed helper path from configuration
            [str(self.helper), *args, "--key", str(self.key_file)],
            input=data, capture_output=True, timeout=10, check=False,
        )
        if proc.returncode != 0:
            raise IdentityError(f"se-sign failed: {proc.stderr.decode(errors='replace').strip()}")
        return proc.stdout

    def public_key(self) -> ec.EllipticCurvePublicKey:
        key = serialization.load_pem_public_key(self._run("pubkey"))
        if not isinstance(key, ec.EllipticCurvePublicKey):
            raise IdentityError("root key is not an EC key")
        return key

    def sign(self, data: bytes) -> bytes:
        return self._run("sign", data=data)


def spki_sha256(key: ec.EllipticCurvePublicKey) -> str:
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()


def _canonical(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _ts(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Endorsement:
    """The root's signed statement: "this intermediate key is ours until not_after"."""

    body: dict
    signature: bytes

    def to_json(self) -> str:
        return json.dumps({"body": self.body, "signature": base64.b64encode(self.signature).decode()})

    @classmethod
    def from_json(cls, text: str) -> Endorsement:
        try:
            data = json.loads(text)
            return cls(data["body"], base64.b64decode(data["signature"], validate=True))
        except (ValueError, KeyError, TypeError) as exc:
            raise IdentityError("malformed endorsement") from exc


def endorse(root: Signer, intermediate: ec.EllipticCurvePublicKey, now: datetime) -> Endorsement:
    body = {
        "v": 1,
        "intermediate_spki_sha256": spki_sha256(intermediate),
        "not_before": _ts(now - CLOCK_SKEW),
        "not_after": _ts(now + INTERMEDIATE_LIFETIME),
    }
    return Endorsement(body, root.sign(_canonical(body)))


def check_endorsement(
    endorsement: Endorsement, root_public: ec.EllipticCurvePublicKey,
    intermediate: x509.Certificate, now: datetime,
) -> None:
    body = endorsement.body
    try:
        root_public.verify(endorsement.signature, _canonical(body), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise IdentityError("endorsement is not signed by the root") from exc
    if body.get("v") != 1:
        raise IdentityError("unknown endorsement version")
    key = intermediate.public_key()
    if not isinstance(key, ec.EllipticCurvePublicKey) or body.get("intermediate_spki_sha256") != spki_sha256(key):
        raise IdentityError("endorsement is for a different intermediate")
    try:
        start, end = datetime.fromisoformat(body["not_before"]), datetime.fromisoformat(body["not_after"])
    except (KeyError, TypeError, ValueError) as exc:
        raise IdentityError("endorsement has bad validity times") from exc
    if not start <= now <= end:
        raise IdentityError("endorsement is not valid now")


@dataclass
class Issuer:
    """Holds the day's intermediate key in memory and issues one-hour agent certificates."""

    registry: Registry
    intermediate: SoftwareSigner
    intermediate_cert: x509.Certificate
    endorsement: Endorsement

    @classmethod
    def start(cls, root: Signer, registry: Registry, now: datetime) -> Issuer:
        signer = SoftwareSigner()
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{registry.trust_domain} intermediate")])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(signer.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - CLOCK_SKEW)
            .not_valid_after(now + INTERMEDIATE_LIFETIME)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True
            )
            .add_extension(
                # A URI constraint is a bare host name (RFC 5280). With `spiffe://` in it, Envoy
                # and OpenSSL refuse every certificate this intermediate signs.
                x509.NameConstraints(
                    permitted_subtrees=[x509.UniformResourceIdentifier(registry.trust_domain)],
                    excluded_subtrees=None,
                ),
                critical=True,
            )
            .sign(signer.key, CERT_HASH)
        )
        return cls(registry, signer, cert, endorse(root, signer.public_key(), now))

    def issue(self, agent_name: str, agent_key: ec.EllipticCurvePublicKey, now: datetime) -> x509.Certificate:
        agent = self.registry.get(agent_name)
        if agent is None:
            raise IdentityError(f"{agent_name!r} is not in the registry, or is switched off")
        if not isinstance(agent_key, ec.EllipticCurvePublicKey) or agent_key.curve.name != "secp384r1":
            raise IdentityError("agent keys must be P-384")
        lifetime = timedelta(minutes=self.registry.certificate_lifetime_minutes)
        not_after = min(now + lifetime, self.intermediate_cert.not_valid_after_utc)
        return (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, agent.name)]))
            .issuer_name(self.intermediate_cert.subject)
            .public_key(agent_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - CLOCK_SKEW)
            .not_valid_after(not_after)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.UniformResourceIdentifier(agent.spiffe_id(self.registry.trust_domain))]
                ),
                critical=True,
            )
            .add_extension(
                x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True
            )
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]),
                critical=False,
            )
            .sign(self.intermediate.key, CERT_HASH)
        )


SYSTEM_IDENTITIES = frozenset({"appliance"})


def issue_system(issuer: Issuer, name: str, key: ec.EllipticCurvePublicKey, now: datetime) -> x509.Certificate:
    """A server certificate for a platform service such as the appliance's Envoy."""
    if name not in SYSTEM_IDENTITIES:
        raise IdentityError(f"{name!r} is not a platform service")
    spiffe = f"spiffe://{issuer.registry.trust_domain}/system/{name}"
    lifetime = timedelta(minutes=issuer.registry.certificate_lifetime_minutes)
    return (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(issuer.intermediate_cert.subject)
        .public_key(key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - CLOCK_SKEW)
        .not_valid_after(min(now + lifetime, issuer.intermediate_cert.not_valid_after_utc))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(spiffe), x509.DNSName(name)]),
            critical=False,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(issuer.intermediate.key, CERT_HASH)
    )


@dataclass(frozen=True)
class TrustBundle:
    """What a verifier needs: the pinned root key, today's intermediate and its endorsement."""

    root_public: ec.EllipticCurvePublicKey
    intermediate_cert: x509.Certificate
    endorsement: Endorsement


def verify_certificate(cert: x509.Certificate, trust: TrustBundle, registry: Registry, now: datetime) -> Agent:
    """Return the agent a certificate proves, or raise IdentityError."""
    check_endorsement(trust.endorsement, trust.root_public, trust.intermediate_cert, now)
    issuer_key = trust.intermediate_cert.public_key()
    if not isinstance(issuer_key, ec.EllipticCurvePublicKey):
        raise IdentityError("intermediate is not an EC key")
    if cert.issuer != trust.intermediate_cert.subject:
        raise IdentityError("certificate was not issued by the current intermediate")
    try:
        issuer_key.verify(cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(CERT_HASH))
    except InvalidSignature as exc:
        raise IdentityError("certificate signature is invalid") from exc
    if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
        raise IdentityError("certificate has expired or is not yet valid")
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        basic = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound as exc:
        raise IdentityError("certificate is missing required extensions") from exc
    if basic.ca:
        raise IdentityError("an agent certificate must not be a CA")
    uris = san.get_values_for_type(x509.UniformResourceIdentifier)
    if len(uris) != 1 or len(list(san)) != 1:
        raise IdentityError("certificate must carry exactly one SPIFFE ID")
    agent = registry.by_spiffe_id(uris[0])
    if agent is None:
        raise IdentityError(f"{uris[0]} is not in the registry (unknown or revoked)")
    return agent
