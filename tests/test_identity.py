"""Crypto-bound agent identity (B6): increment 6's "done when".

Unsigned, unknown, expired and replayed requests are refused, and a revoked agent is
locked out within one certificate lifetime.
"""

from __future__ import annotations

import copy
import ssl
from pathlib import Path
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from agent_platform.identity import registry as reg
from agent_platform.identity.ca import (
    Endorsement,
    IdentityError,
    Issuer,
    SoftwareSigner,
    TrustBundle,
    issue_system,
    verify_certificate,
)
from agent_platform.identity.requests import RequestVerifier, sign_request

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
_loaded = reg.load()
REGISTRY = replace(_loaded, agents={n: replace(a, live=True) for n, a in _loaded.agents.items()})  # all switched on


def test_the_pinned_root_is_a_p256_public_key():
    """The public half of the Mac's Secure Enclave key (B6), for verifiers away from the Mac."""
    pem = (Path(__file__).resolve().parent.parent / "config" / "identity" / "root.pub").read_bytes()
    key = load_pem_public_key(pem)
    assert isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1)


@pytest.fixture
def root():
    # Stands in for the Secure Enclave key, which is P-256 like the real one.
    return SoftwareSigner(ec.generate_private_key(ec.SECP256R1()))


@pytest.fixture
def issuer(root):
    return Issuer.start(root, REGISTRY, NOW)


@pytest.fixture
def trust(root, issuer):
    return TrustBundle(root.public_key(), issuer.intermediate_cert, issuer.endorsement)


def new_key():
    return ec.generate_private_key(ec.SECP384R1())


# --- registry -----------------------------------------------------------------------------


def test_registry_in_repo_is_valid():
    assert {"news", "newsletter", "research", "execution"} <= set(REGISTRY.agents)
    assert REGISTRY.certificate_lifetime_minutes <= 60


def test_only_execution_can_reach_the_broker():
    assert [a.name for a in REGISTRY.agents.values() if a.broker] == ["execution"]
    assert REGISTRY.get("research").egress == ()


def _raw():
    import yaml

    return yaml.safe_load(reg.DEFAULT_PATH.read_text())


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["agents"][2].update(egress=["live.trading212.com"]), "only an agent with broker"),
        (lambda d: d["agents"][0].update(broker=True), "only one agent may have broker"),
        (lambda d: d["agents"][0].update(egress=["*.example.com"]), "exact hostnames"),
        (lambda d: d["agents"][0].update(name="News"), "bad agent name"),
        (lambda d: d["agents"].append(dict(d["agents"][0])), "duplicate"),
        (lambda d: d.update(certificate_lifetime_minutes=1440), "at most one hour"),
        (lambda d: d["agents"][0].update(claude_budget_usd_month=50), "0 to 5"),
        (lambda d: d["agents"][0].update(extra=1), "wrong keys"),
        (lambda d: d["agents"][0].pop("live"), "wrong keys"),
        (lambda d: d["agents"][0].update(live="yes"), "live must be"),
        (lambda d: d.update(agents=[]), "non-empty"),
        (lambda d: d["agents"][0].update(area="gardening"), "area must be"),
        (lambda d: d["agents"][0].update(permission_level=5), "0 to 4"),
        (lambda d: d["agents"][0].update(permission_level=True), "0 to 4"),
        # The register can't claim less, or more, than the agent's real access (B175).
        (lambda d: d["agents"][3].update(permission_level=0), "go together"),
        (lambda d: d["agents"][0].update(permission_level=3), "go together"),
        (lambda d: d["agents"][0].update(permission_level=2), "approval step"),
        (lambda d: d["agents"][0].update(permission_level=4), "only write the journal"),
        (lambda d: d["agents"][3].update(permission_level=4), "go together"),
        (lambda d: d["planned"][0].update(egress=["example.com"]), "only a name"),
        (lambda d: d["planned"][0].update(name="news"), "duplicate"),
        # The gateway's orders (B163): a limit for each share, a limit on each day, or no orders.
        (lambda d: d.pop("broker_gateway"), "expected exactly"),
        (lambda d: d["broker_gateway"].update(live="yes"), "live must be"),
        (lambda d: d["broker_gateway"].update(max_orders_per_day=21), "0 to 20"),
        (lambda d: d["broker_gateway"].update(max_quantity={"VUSAl_EQ": 1}), "or neither"),
        (lambda d: d["broker_gateway"].update(max_orders_per_day=3), "or neither"),
        (lambda d: d["broker_gateway"].update(max_orders_per_day=3, max_quantity={"VUSAl_EQ": 0}), "above 0"),
        (lambda d: d["broker_gateway"].update(max_orders_per_day=3, max_quantity={"VUSAl_EQ": float("nan")}), "above 0"),
        (lambda d: d["broker_gateway"].update(max_orders_per_day=3, max_quantity={'x","quantity":9': 1}), "bad ticker"),
    ],
)
def test_registry_mistakes_are_refused(mutate, message):
    data = copy.deepcopy(_raw())
    mutate(data)
    with pytest.raises(reg.RegistryError, match=message):
        reg.parse(data)


def test_an_idea_is_listed_but_gets_nothing(issuer):
    """The register shows planned agents (B175); no code that grants access can see them."""
    from agent_platform.appliance import render

    ideas = {p.name for p in REGISTRY.planned}
    assert ideas and not ideas & set(REGISTRY.agents)
    assert not ideas & set(render.opa_data(REGISTRY)["agents"])
    for name in ideas:
        assert REGISTRY.get(name) is None
        with pytest.raises(IdentityError):
            issuer.issue(name, new_key().public_key(), NOW)


# --- certificates -------------------------------------------------------------------------


def test_issued_certificate_proves_the_agent(issuer, trust):
    cert = issuer.issue("news", new_key().public_key(), NOW)
    agent = verify_certificate(cert, trust, REGISTRY, NOW + timedelta(minutes=30))
    assert agent.name == "news"
    assert cert.not_valid_after_utc - NOW <= timedelta(hours=1)


def test_a_real_tls_stack_accepts_the_agent_and_server_certificates(root, tmp_path):
    """Envoy uses BoringSSL; OpenSSL checks the same chain rules, name constraints included."""
    now = datetime.now(UTC)
    live = Issuer.start(root, REGISTRY, now)
    ca = tmp_path / "ca.pem"
    ca.write_bytes(live.intermediate_cert.public_bytes(serialization.Encoding.PEM))

    def context(side, cert, key):
        pem = tmp_path / f"{side.name}.pem"
        pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        ctx = ssl.SSLContext(side)
        ctx.load_cert_chain(pem)
        ctx.load_verify_locations(ca)
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx

    server_key, agent_key = (ec.generate_private_key(ec.SECP384R1()) for _ in range(2))
    server = context(ssl.PROTOCOL_TLS_SERVER, issue_system(live, "appliance", server_key.public_key(), now), server_key)
    client = context(ssl.PROTOCOL_TLS_CLIENT, live.issue("execution", agent_key.public_key(), now), agent_key)

    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    c = client.wrap_bio(to_client, to_server, server_hostname="appliance")
    s = server.wrap_bio(to_server, to_client, server_side=True)
    pending = [c, s]
    for _ in range(10):
        for end in list(pending):
            try:
                end.do_handshake()
                pending.remove(end)
            except ssl.SSLWantReadError:
                pass
    assert not pending
    assert s.getpeercert()["subjectAltName"] == (("URI", "spiffe://platform/agent/execution"),)


def test_unknown_agents_get_no_certificate(issuer):
    with pytest.raises(IdentityError, match="not in the registry"):
        issuer.issue("intruder", new_key().public_key(), NOW)


def test_only_p384_keys(issuer):
    with pytest.raises(IdentityError, match="P-384"):
        issuer.issue("news", ec.generate_private_key(ec.SECP256R1()).public_key(), NOW)


def test_software_keys_are_p384_and_certificates_use_sha384(issuer):
    """B105: only the Secure Enclave root is P-256; every software key is P-384."""
    assert SoftwareSigner().key.curve.name == "secp384r1"
    assert issuer.intermediate_cert.public_key().curve.name == "secp384r1"
    cert = issuer.issue("news", new_key().public_key(), NOW)
    assert cert.signature_hash_algorithm.name == "sha384"
    assert issuer.intermediate_cert.signature_hash_algorithm.name == "sha384"


def test_certificate_expires_after_one_hour(issuer, trust):
    cert = issuer.issue("news", new_key().public_key(), NOW)
    with pytest.raises(IdentityError, match="expired"):
        verify_certificate(cert, trust, REGISTRY, NOW + timedelta(minutes=61))


def test_revoked_agent_is_locked_out(issuer, trust):
    """Removing an agent from the registry refuses its still-valid certificate immediately."""
    cert = issuer.issue("news", new_key().public_key(), NOW)
    data = copy.deepcopy(_raw())
    data["agents"] = [a for a in data["agents"] if a["name"] != "news"]
    revoked = reg.parse(data)
    with pytest.raises(IdentityError, match="unknown or revoked"):
        verify_certificate(cert, trust, revoked, NOW + timedelta(minutes=5))


def test_an_agent_that_is_switched_off_gets_nothing(issuer, trust):
    """B165: no new certificate, and one it already holds stops working at once."""
    cert = issuer.issue("news", new_key().public_key(), NOW)
    off = replace(REGISTRY, agents={**REGISTRY.agents, "news": replace(REGISTRY.agents["news"], live=False)})
    with pytest.raises(IdentityError, match="unknown or revoked"):
        verify_certificate(cert, trust, off, NOW)
    issuer.registry = off
    with pytest.raises(IdentityError, match="switched off"):
        issuer.issue("news", new_key().public_key(), NOW)
    assert issuer.issue("ops", new_key().public_key(), NOW), "the others carry on"


def test_certificate_from_another_issuer_is_refused(root, trust):
    rogue = Issuer.start(SoftwareSigner(), REGISTRY, NOW)
    cert = rogue.issue("execution", new_key().public_key(), NOW)
    with pytest.raises(IdentityError):
        verify_certificate(cert, trust, REGISTRY, NOW)


def test_intermediate_not_endorsed_by_the_root_is_refused(issuer):
    other_root = SoftwareSigner()
    trust = TrustBundle(other_root.public_key(), issuer.intermediate_cert, issuer.endorsement)
    cert = issuer.issue("news", new_key().public_key(), NOW)
    with pytest.raises(IdentityError, match="not signed by the root"):
        verify_certificate(cert, trust, REGISTRY, NOW)


def test_endorsement_cannot_be_moved_to_another_intermediate(root, issuer):
    other = Issuer.start(root, REGISTRY, NOW)
    trust = TrustBundle(root.public_key(), other.intermediate_cert, issuer.endorsement)
    with pytest.raises(IdentityError, match="different intermediate"):
        verify_certificate(other.issue("news", new_key().public_key(), NOW), trust, REGISTRY, NOW)


def test_intermediate_expires_after_a_day(issuer, trust):
    later = NOW + timedelta(hours=25)
    cert = issuer.issue("news", new_key().public_key(), NOW)
    with pytest.raises(IdentityError, match="not valid now"):
        verify_certificate(cert, trust, REGISTRY, later)


def test_endorsement_round_trips_and_rejects_garbage(issuer):
    assert Endorsement.from_json(issuer.endorsement.to_json()) == issuer.endorsement
    with pytest.raises(IdentityError):
        Endorsement.from_json("{not json")


def test_leaf_cannot_outlive_the_intermediate(root):
    issuer = Issuer.start(root, REGISTRY, NOW)
    late = NOW + timedelta(hours=23, minutes=30)
    cert = issuer.issue("news", new_key().public_key(), late)
    assert cert.not_valid_after_utc <= issuer.intermediate_cert.not_valid_after_utc


# --- signed requests ----------------------------------------------------------------------


@pytest.fixture
def agent(issuer):
    key = new_key()
    return key, issuer.issue("execution", key.public_key(), NOW)


@pytest.fixture
def verifier(trust):
    return RequestVerifier(trust, REGISTRY)


def test_signed_request_is_accepted(agent, verifier):
    key, cert = agent
    header = sign_request(key, cert, "POST", "/journal", b'{"x":1}', NOW)
    assert verifier.verify(header, "POST", "/journal", b'{"x":1}', NOW).name == "execution"


@pytest.mark.parametrize("header", [None, "", "garbage", '{"cert":"x"}'])
def test_unsigned_or_malformed_requests_are_refused(verifier, header):
    with pytest.raises(IdentityError):
        verifier.verify(header, "POST", "/journal", b"", NOW)


def test_replayed_request_is_refused(agent, verifier):
    key, cert = agent
    header = sign_request(key, cert, "POST", "/journal", b"{}", NOW)
    verifier.verify(header, "POST", "/journal", b"{}", NOW)
    with pytest.raises(IdentityError, match="replayed"):
        verifier.verify(header, "POST", "/journal", b"{}", NOW + timedelta(seconds=5))


def test_stale_request_is_refused(agent, verifier):
    key, cert = agent
    header = sign_request(key, cert, "POST", "/journal", b"{}", NOW - timedelta(minutes=5))
    with pytest.raises(IdentityError, match="window"):
        verifier.verify(header, "POST", "/journal", b"{}", NOW)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [("GET", "/journal", b"{}"), ("POST", "/orders", b"{}"), ("POST", "/journal", b'{"qty":100}')],
)
def test_tampered_request_is_refused(agent, verifier, method, path, body):
    key, cert = agent
    header = sign_request(key, cert, "POST", "/journal", b"{}", NOW)
    with pytest.raises(IdentityError, match="does not match"):
        verifier.verify(header, method, path, body, NOW)


def test_stolen_certificate_without_its_key_is_useless(agent, verifier):
    _, cert = agent
    header = sign_request(new_key(), cert, "POST", "/journal", b"{}", NOW)
    with pytest.raises(IdentityError, match="does not match"):
        verifier.verify(header, "POST", "/journal", b"{}", NOW)


def test_expired_certificate_request_is_refused(agent, verifier):
    key, cert = agent
    later = NOW + timedelta(minutes=90)
    header = sign_request(key, cert, "POST", "/journal", b"{}", later)
    with pytest.raises(IdentityError, match="expired"):
        verifier.verify(header, "POST", "/journal", b"{}", later)


# --- Secure Enclave helper ----------------------------------------------------------------


def test_secure_enclave_helper_never_exports_the_private_key():
    """The Swift helper may print the public key and signatures, never key material."""

    source = (Path(__file__).resolve().parent.parent / "mac" / "identity" / "se-sign.swift").read_text()
    assert "SecureEnclave.P256.Signing.PrivateKey" in source
    assert "rawRepresentation" not in source and "x963Representation" not in source
    assert source.count("dataRepresentation") == 2  # write the handle once, read it once
    assert "refusing to overwrite" in source
    assert "kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly" in source  # works with the screen locked
    assert source.index("isValidSignature") < source.index("createFile")  # proven before it is saved
    assert "try?" not in source.split("switch command")[1], "say why the Secure Enclave refused"


def test_secure_enclave_signer_reports_helper_failure(tmp_path):
    from agent_platform.identity.ca import SecureEnclaveSigner

    signer = SecureEnclaveSigner(Path("/usr/bin/false"), tmp_path / "root.key")
    with pytest.raises(IdentityError, match="se-sign failed"):
        signer.sign(b"x")


def test_secure_enclave_signer_with_a_fake_helper(tmp_path):
    """Drive SecureEnclaveSigner end to end with a stand-in helper backed by a software key."""
    import stat
    import sys

    from cryptography.hazmat.primitives import serialization

    from agent_platform.identity.ca import SecureEnclaveSigner

    key = new_key()
    pem = tmp_path / "k.pem"
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    helper = tmp_path / "se-sign"
    helper.write_text(f"""#!{sys.executable}
import sys
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
k = serialization.load_pem_private_key(open({str(pem)!r}, "rb").read(), None)
if sys.argv[1] == "pubkey":
    sys.stdout.buffer.write(k.public_key().public_bytes(serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo))
else:
    sys.stdout.buffer.write(k.sign(sys.stdin.buffer.read(), ec.ECDSA(hashes.SHA256())))
""")
    helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
    signer = SecureEnclaveSigner(helper, tmp_path / "unused.key")
    issuer = Issuer.start(signer, REGISTRY, NOW)
    trust = TrustBundle(signer.public_key(), issuer.intermediate_cert, issuer.endorsement)
    cert = issuer.issue("news", new_key().public_key(), NOW)
    assert verify_certificate(cert, trust, REGISTRY, NOW).name == "news"
