"""Repository hygiene: rules that keep a public repo safe and the CI supply chain pinned.

These tests enforce decisions B14 (public repo), B20 (SHA-pinned actions) and the
"what never goes in this repo" rule in the README.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))

SHA_PIN = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
FORBIDDEN_NAMES = re.compile(
    r"(^|/)(\.env(\..*)?|id_(rsa|ed25519|ecdsa)|credentials(\.json)?|.*\.(pem|key|p12|pfx|tfstate|tfstate\.backup|tfvars))$"
)
ALLOWED_FORBIDDEN = {".env.example"}
OCID = re.compile(r"ocid1\.[a-z0-9]+\.", re.IGNORECASE)
IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
ALLOWED_IPS = {"127.0.0.1", "0.0.0.0", "1.1.1.1"}  # the last is a public resolver, used as "the internet"
# The first address of blocks the standards set aside, as written in a rule that refuses them. No machine has one.
ALLOWED_IPS |= {"100.64.0.0", "169.254.0.0", "224.0.0.0"}
SKIP_CONTENT_SCAN = {"uv.lock"}
SKIP_CONTENT_DIRS = ("requirements/",)


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def iter_uses(node):
    """Yield every value of a `uses:` key anywhere in a parsed workflow."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "uses" and isinstance(value, str):
                yield value
            else:
                yield from iter_uses(value)
    elif isinstance(node, list):
        for item in node:
            yield from iter_uses(item)


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def test_workflows_exist():
    assert WORKFLOWS, "expected at least one workflow in .github/workflows"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_actions_are_pinned_to_full_sha(workflow: Path):
    unpinned = [
        uses
        for uses in iter_uses(load(workflow))
        if not uses.startswith("./") and not SHA_PIN.match(uses)
    ]
    assert not unpinned, f"{workflow.name}: pin these to a 40-character commit SHA: {unpinned}"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_workflows_declare_top_level_permissions(workflow: Path):
    assert "permissions" in load(workflow), (
        f"{workflow.name}: declare top-level `permissions:` so the token is least-privilege"
    )


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_checkout_does_not_persist_credentials(workflow: Path):
    for job_name, job in (load(workflow).get("jobs") or {}).items():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert (step.get("with") or {}).get("persist-credentials") is False, (
                    f"{workflow.name}:{job_name}: set `persist-credentials: false` on checkout"
                )


def test_no_forbidden_files_tracked():
    bad = [
        f for f in tracked_files()
        if FORBIDDEN_NAMES.search(f) and Path(f).name not in ALLOWED_FORBIDDEN
    ]
    assert not bad, f"these files must never be committed: {bad}"


def _harmless_ip(text: str) -> bool:
    """Private ranges (10/8, 172.16/12, 192.168/16) and loopback reveal nothing."""
    if text in ALLOWED_IPS:
        return True
    addr = ipaddress.ip_address(text)
    return addr.is_private and not addr.is_link_local


def _scannable(path: str) -> bool:
    return path not in SKIP_CONTENT_SCAN and not path.startswith(SKIP_CONTENT_DIRS)


def test_no_cloud_identifiers_or_ip_addresses():
    findings = []
    for rel in filter(_scannable, tracked_files()):
        path = ROOT / rel
        try:
            text = path.read_text()
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if OCID.search(line):
                findings.append(f"{rel}:{lineno}: OCI identifier")
            for match in IPV4.finditer(line):
                octets = [int(g) for g in match.groups()]
                if all(o <= 255 for o in octets) and not _harmless_ip(match.group(0)):
                    findings.append(f"{rel}:{lineno}: IP address {match.group(0)}")
    assert not findings, "keep identifiers out of the public repo:\n" + "\n".join(findings)


def test_every_opentofu_root_locks_its_providers():
    """Each root pins every provider it uses to one version, with registry checksums."""
    roots = sorted(p.parent for p in (ROOT / "infra").glob("*/versions.tf"))
    assert roots, "no OpenTofu roots found"
    files = tracked_files()
    for root in roots:
        lock = root / ".terraform.lock.hcl"
        assert lock.relative_to(ROOT).as_posix() in files, f"{root.name}: commit .terraform.lock.hcl"
        blocks = re.findall(r'^provider "[^"/]+/([^"]+)" \{\n(.*?)^\}', lock.read_text(), re.M | re.S)
        used = set(re.findall(r'source\s*=\s*"([^"]+)"', (root / "versions.tf").read_text()))
        assert used and used <= {name for name, _ in blocks}, f"{root.name}: {used} not all locked"
        for name, body in blocks:
            assert re.search(r'version\s*=\s*"\d+\.\d+\.\d+"', body), f"{root.name}: {name}"
            assert '"zh:' in body and '"h1:' in body, f"{root.name}: {name} has no checksums"
