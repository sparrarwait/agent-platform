"""How agents get their certificates (decisions B46, B47, B150)."""

from __future__ import annotations

import dataclasses
import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from agent_platform.agents.appliance import ApplianceError, Identity
from agent_platform.identity import agentcerts, issuerd
from agent_platform.identity.agentcerts import AgentCertificates
from agent_platform.identity.ca import IdentityError, Issuer, SoftwareSigner
from agent_platform.identity.registry import load

NOW = datetime.now(UTC).replace(microsecond=0)
REGISTRY = load()
PEM, SPKI = serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo


@pytest.fixture
def home(tmp_path):
    for part in ("request", "issued"):
        (tmp_path / "ops" / "identity" / part).mkdir(parents=True)
    return tmp_path


def issuer(now=NOW):
    return Issuer.start(SoftwareSigner(), REGISTRY, now)


def issued(home) -> x509.Certificate:
    return x509.load_pem_x509_certificate(
        json.loads((home / "ops" / "identity" / "issued" / "identity.json").read_text())["certificate"].encode())


def test_an_agent_gets_a_certificate_for_the_key_it_made(home):
    me = Identity(home / "ops" / "identity", scratch=home)
    with pytest.raises(ApplianceError, match="no certificate yet"):
        me.current()
    assert AgentCertificates(home).refresh(issuer(), NOW) == (["ops"], [])
    cert, ca = me.current()
    [uri] = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
        x509.UniformResourceIdentifier)
    assert uri == "spiffe://platform/agent/ops"
    assert "BEGIN CERTIFICATE" in ca
    assert me.tls()
    # A new run has a new key, and must not use the old run's certificate.
    with pytest.raises(ApplianceError, match="earlier run"):
        Identity(home / "ops" / "identity", scratch=home).current()


def test_the_private_key_never_reaches_the_shared_directories(home):
    Identity(home / "ops" / "identity", scratch=home / "ops")
    for path in (home / "ops" / "identity").rglob("*"):
        assert path.is_dir() or b"PRIVATE" not in path.read_bytes()


def test_renewal_is_every_20_minutes_or_when_the_intermediate_changes(home):
    Identity(home / "ops" / "identity", scratch=home)
    certs, first = AgentCertificates(home), issuer()
    certs.refresh(first, NOW)
    assert certs.refresh(first, NOW + timedelta(minutes=19)) == ([], [])
    assert certs.refresh(first, NOW + timedelta(minutes=20)) == (["ops"], [])
    second = issuer(NOW + timedelta(minutes=21))
    assert certs.refresh(second, NOW + timedelta(minutes=21)) == (["ops"], [])
    assert issued(home).issuer == second.intermediate_cert.subject


def _write(path, kind):
    if kind == "link":
        secret = path.parent.parent / "secret.pem"
        secret.write_bytes(ec.generate_private_key(ec.SECP384R1()).public_key().public_bytes(PEM, SPKI))
        path.symlink_to(secret)
    elif kind == "pipe":
        os.mkfifo(path)
    elif kind == "directory":
        path.mkdir()
    elif kind == "big":
        path.write_bytes(b"x" * 5000)
    elif kind == "rubbish":
        path.write_text("hello")
    elif kind == "rsa":
        path.write_bytes(rsa.generate_private_key(65537, 2048).public_key().public_bytes(PEM, SPKI))
    elif kind == "p256":
        path.write_bytes(ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(PEM, SPKI))


@pytest.mark.parametrize("kind", ["link", "pipe", "directory", "big", "rubbish", "rsa", "p256"])
def test_a_strange_request_is_refused_and_nothing_hangs(home, kind):
    _write(home / "ops" / "identity" / "request" / agentcerts.REQUEST, kind)
    served, problems = AgentCertificates(home).refresh(issuer(), NOW)
    assert served == [] and len(problems) == 1 and problems[0].startswith("ops: ")
    assert not (home / "ops" / "identity" / "issued" / "identity.json").exists()


def test_an_agent_that_is_not_in_the_registry_is_ignored(home):
    (home / "ops").rename(home / "stranger")
    Identity(home / "stranger" / "identity", scratch=home)
    assert AgentCertificates(home).refresh(issuer(), NOW) == ([], [])


def _daemon(home, registry):
    root = SoftwareSigner()
    return issuerd.Daemon(root, root.public_key(), lambda: registry[0], home / "trust", agents=AgentCertificates(home))


def test_removing_an_agent_stops_its_next_certificate(home):
    Identity(home / "ops" / "identity", scratch=home)
    registry = [REGISTRY]
    d = _daemon(home, registry)
    d.step(NOW)
    assert d.serve_agents(NOW)[0] == ["ops"]
    registry[0] = dataclasses.replace(REGISTRY, agents={k: v for k, v in REGISTRY.agents.items() if k != "ops"})
    assert d.serve_agents(NOW + timedelta(minutes=30)) == ([], [])


def test_an_agent_switched_off_is_not_served_until_it_is_on_again(home):
    """B165. Silently: an agent waiting with its switch off is not a problem to log."""
    Identity(home / "ops" / "identity", scratch=home)
    off = dataclasses.replace(REGISTRY, agents={
        **REGISTRY.agents, "ops": dataclasses.replace(REGISTRY.agents["ops"], live=False)})
    registry = [REGISTRY]
    d = _daemon(home, registry)
    d.step(NOW)
    served = []
    for minute, registry[0] in enumerate((REGISTRY, off, REGISTRY)):
        served.append(d.serve_agents(NOW + timedelta(minutes=minute)))
    assert served == [(["ops"], []), ([], []), (["ops"], [])]


def test_agent_trouble_never_stops_envoys_certificates(home):
    lines, naps = [], []
    d = _daemon(home, [REGISTRY])
    d.step(NOW)
    d.load_registry = lambda: (_ for _ in ()).throw(IdentityError("bad registry"))
    issuerd.wait_serving_agents(d, timedelta(minutes=1), lambda: NOW, naps.append, lines.append, None)
    assert sum(naps) == 60 and lines == ["agent certificates failed: IdentityError: bad registry"]


def test_agent_certificate_times_reach_prometheus(home):
    Identity(home / "ops" / "identity", scratch=home)
    d = _daemon(home, [REGISTRY])
    d.step(NOW)
    issuerd.wait_serving_agents(d, timedelta(seconds=5), lambda: NOW, lambda _: None, lambda _: None, home / "metrics")
    text = (home / "metrics" / "agent_certificates.prom").read_text()
    assert f'{{agent="ops",kind="agent"}} {NOW.timestamp()!r}' in text
