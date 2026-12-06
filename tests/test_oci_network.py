"""Static checks on the OCI network code: no inbound access, no public addresses.

These run on every pull request without touching the cloud. The live state is
checked after each apply by scripts/oci-attest.sh.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OCI = ROOT / "infra" / "oci"


def tf_text() -> str:
    return "\n".join(p.read_text() for p in sorted(OCI.glob("*.tf")))


def blocks(kind: str, text: str) -> list[str]:
    """Return the bodies of `resource "<kind>" "<name>" { ... }` blocks."""
    out = []
    for match in re.finditer(rf'resource\s+"{kind}"\s+"[^"]+"\s*{{', text):
        depth, i = 1, match.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        out.append(text[match.end() : i - 1])
    return out


def test_no_ingress_rules_anywhere():
    assert "ingress_security_rules" not in tf_text(), "inbound rules are not allowed (principle 4)"


def test_default_security_list_is_taken_over():
    # Unmanaged, the VCN's default security list allows SSH from anywhere.
    assert blocks("oci_core_default_security_list", tf_text()), (
        "manage the default security list so its default SSH rule is removed"
    )


def test_no_internet_gateway():
    assert not blocks("oci_core_internet_gateway", tf_text()), (
        "an internet gateway would allow inbound traffic; use the NAT gateway"
    )


def test_every_subnet_forbids_public_ips():
    subnets = blocks("oci_core_subnet", tf_text())
    assert subnets, "expected at least one subnet"
    for body in subnets:
        assert re.search(r"prohibit_public_ip_on_vnic\s*=\s*true", body), (
            "every subnet must set prohibit_public_ip_on_vnic = true"
        )


def test_buckets_are_private_versioned_and_encrypted():
    buckets = blocks("oci_objectstorage_bucket", tf_text())
    assert buckets, "expected buckets"
    for body in buckets:
        assert re.search(r'access_type\s*=\s*"NoPublicAccess"', body)
        assert re.search(r'versioning\s*=\s*"Enabled"', body)
        assert "kms_key_id" in body


def test_vault_is_the_free_default_type():
    for body in blocks("oci_kms_vault", tf_text()):
        assert re.search(r'vault_type\s*=\s*"DEFAULT"', body), (
            "a VIRTUAL_PRIVATE vault is billed; use DEFAULT"
        )
