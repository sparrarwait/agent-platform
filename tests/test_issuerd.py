"""The issuer daemon keeps the appliance's trust directory fresh (B46, B82, B83)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from agent_platform.identity import issuerd
from agent_platform.identity.ca import IdentityError, SoftwareSigner
from agent_platform.identity.registry import load

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
REGISTRY = load()


class CountingSigner(SoftwareSigner):
    def __init__(self) -> None:
        super().__init__()
        self.signatures = 0

    def sign(self, data: bytes) -> bytes:
        self.signatures += 1
        return super().sign(data)


def daemon(tmp_path: Path, root=None, pinned=None) -> issuerd.Daemon:
    root = root or CountingSigner()
    return issuerd.Daemon(root, pinned or root.public_key(), lambda: REGISTRY, tmp_path / "trust")


def test_first_step_endorses_an_intermediate_and_writes_a_set(tmp_path):
    d = daemon(tmp_path)
    target = d.step(NOW)
    assert d.root.signatures == 1
    assert (tmp_path / "trust" / "current").resolve() == target.resolve()


def test_refreshes_reuse_the_intermediate_until_near_expiry(tmp_path):
    d = daemon(tmp_path)
    for minutes in range(0, 21 * 60, 20):  # 21 hours of refreshes
        d.step(NOW + timedelta(minutes=minutes))
    assert d.root.signatures == 1, "the Secure Enclave signs once a day, not every refresh"
    d.step(NOW + timedelta(hours=22, minutes=1))  # inside the two-hour renewal window
    assert d.root.signatures == 2


def test_server_certificate_never_outlives_the_refresh_margin(tmp_path):
    from cryptography import x509

    d = daemon(tmp_path)
    target = d.step(NOW)
    cert = x509.load_pem_x509_certificate((target / "appliance.pem").read_bytes())
    lifetime = cert.not_valid_after_utc - NOW
    assert issuerd.REFRESH * 2 < lifetime <= timedelta(hours=1), "two refreshes can fail before Envoy's cert expires"


def test_a_key_that_is_not_the_pinned_root_is_never_used(tmp_path):
    root = CountingSigner()
    d = daemon(tmp_path, root=root, pinned=SoftwareSigner().public_key())
    with pytest.raises(IdentityError, match="pinned root"):
        d.step(NOW)
    assert root.signatures == 0
    assert not (tmp_path / "trust").exists()


def test_serve_keeps_going_after_a_failure(tmp_path):
    root = CountingSigner()
    d = daemon(tmp_path, root=root, pinned=SoftwareSigner().public_key())
    logs, sleeps = [], []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        issuerd.serve(d, clock=lambda: NOW, sleep=sleep, log=logs.append)
    assert sleeps == [issuerd.RETRY.total_seconds()] * 2
    assert all("refresh failed" in line for line in logs)


def test_serve_once_reports_success(tmp_path):
    logs = []
    assert issuerd.serve(daemon(tmp_path), once=True, clock=lambda: NOW, log=logs.append) == 0
    assert logs[0].startswith("trust set set-")


def test_pinned_root_must_be_p256(tmp_path):
    from cryptography.hazmat.primitives.asymmetric import ec

    path = tmp_path / "root.pub"
    key = ec.generate_private_key(ec.SECP384R1()).public_key()
    path.write_bytes(key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    with pytest.raises(IdentityError):
        issuerd.load_pinned_root(path)
    # The real root is the Secure Enclave's P-256 key; software keys default to P-384 (B105).
    good = SoftwareSigner(ec.generate_private_key(ec.SECP256R1())).public_key()
    path.write_bytes(good.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    assert issuerd.load_pinned_root(path) == good


# --- certificate times for Prometheus (B101) --------------------------------------------------


def _prom(path: Path) -> dict[tuple[str, str], float]:
    import re

    out = {}
    for line in path.read_text().splitlines():
        if line.startswith("#"):
            continue
        m = re.fullmatch(r'(\w+)(?:\{kind="(\w+)"\})? (\S+)', line)
        assert m, line
        out[(m.group(1), m.group(2) or "")] = float(m.group(3))
    return out


def test_each_refresh_leaves_certificate_times_for_prometheus(tmp_path):
    d = daemon(tmp_path)
    now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    assert issuerd.serve(d, once=True, clock=lambda: now, log=lambda m: None, textfile_dir=tmp_path / "metrics") == 0
    facts = _prom(tmp_path / "metrics" / "issuer.prom")
    assert facts[("platform_issuer_last_success_timestamp_seconds", "")] == now.timestamp()
    issued = facts[("platform_certificate_newest_issued_timestamp_seconds", "appliance")]
    assert now.timestamp() - 300 <= issued <= now.timestamp()  # backdated by the clock-skew allowance only
    assert facts[("platform_certificate_not_after_timestamp_seconds", "appliance")] > now.timestamp()
    assert facts[("platform_certificate_not_after_timestamp_seconds", "intermediate")] > now.timestamp()


def test_a_failed_refresh_leaves_the_old_times_to_age(tmp_path):
    d = daemon(tmp_path, pinned=SoftwareSigner().public_key())  # not the root: every refresh fails
    assert issuerd.serve(d, once=True, log=lambda m: None, textfile_dir=tmp_path / "metrics") == 1
    assert not (tmp_path / "metrics" / "issuer.prom").exists()
