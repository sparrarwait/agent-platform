"""scripts/oci-attest.sh passes on the infrastructure we build and fails on anything else.

The script runs for real against a stand-in `oci` that answers from a table. Like the real
CLI, the stand-in prints nothing at all for an empty list.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "oci-attest.sh"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")

STUB = """#!/usr/bin/env python3
import json, os, sys
args = " ".join(sys.argv[1:])
for prefix, answer in json.load(open(os.environ["OCI_ANSWERS"])):
    if args.startswith(prefix):
        if answer == "ERROR":
            sys.exit("ServiceError")
        if isinstance(answer, str):
            print(answer)
        elif answer:
            print(json.dumps({"data": answer}))
        sys.exit(0)
sys.exit("unexpected call: " + args)
"""


def rule(amount: int, unit: str = "DAYS") -> dict:
    return {"display-name": "keep", "duration": {"time-amount": amount, "time-unit": unit}}


def bucket(versioning: str, access: str = "NoPublicAccess") -> dict:
    return {"public-access-type": access, "versioning": versioning}


# What the first apply builds: no gateways or security groups, and retention on backups.
GOOD = {
    "iam compartment list": "test-compartment",
    "network security-list list": [{"ingress-security-rules": []}, {"ingress-security-rules": []}],
    "network nsg list": [],
    "network nsg rules list": [],
    "network internet-gateway list": [],
    "network subnet list": [{"prohibit-public-ip-on-vnic": True}],
    "budgets budget list": [{"display-name": "free-tier-tripwire"}],
    "os bucket get --bucket-name platform-tfstate": bucket("Enabled"),
    "os bucket get --bucket-name platform-backups": bucket("Disabled"),
    "os retention-rule list --bucket-name platform-backups": {"items": [rule(30)]},
}


def attest(tmp_path: Path, **changes) -> subprocess.CompletedProcess:
    answers = GOOD | changes.get("answers", {})
    stub = tmp_path / "oci"
    stub.write_text(STUB)
    stub.chmod(0o755)
    table = tmp_path / "answers.json"
    table.write_text(json.dumps(list(answers.items())))
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "OCI_ANSWERS": str(table),
        "TF_VAR_tenancy_ocid": "test-tenancy",
    }
    return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False, timeout=60)


def test_passes_on_what_the_first_apply_builds(tmp_path):
    out = attest(tmp_path)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "FAIL" not in out.stdout and "All checks passed." in out.stdout


def test_accepts_retention_rules_returned_as_a_plain_list(tmp_path):
    key = "os retention-rule list --bucket-name platform-backups"
    assert attest(tmp_path, answers={key: [rule(1, "YEARS")]}).returncode == 0


@pytest.mark.parametrize(
    ("call", "answer", "failure"),
    [
        ("network security-list list", [{"ingress-security-rules": [{}]}], "in security lists"),
        ("network internet-gateway list", [{"id": "igw"}], "internet gateway"),
        ("network subnet list", [{"prohibit-public-ip-on-vnic": False}], "allow public IPs"),
        ("budgets budget list", [], "budget tripwire missing"),
        ("os bucket get --bucket-name platform-tfstate", bucket("Disabled"), "bucket platform-tfstate"),
        ("os bucket get --bucket-name platform-backups", bucket("Disabled", "ObjectRead"), "bucket platform-backups"),
        ("os retention-rule list --bucket-name platform-backups", [], "bucket platform-backups"),
        ("os retention-rule list --bucket-name platform-backups", {"items": [rule(7)]}, "bucket platform-backups"),
        # A call that fails, for example on an expired session, must never count as a pass.
        ("network security-list list", "ERROR", "in security lists"),
        ("network nsg list", "ERROR", "network security groups"),
        ("network internet-gateway list", "ERROR", "internet gateway"),
        ("network subnet list", "ERROR", "allow public IPs"),
        ("budgets budget list", "ERROR", "budget tripwire missing"),
        ("os retention-rule list --bucket-name platform-backups", "ERROR", "bucket platform-backups"),
    ],
)
def test_fails_on_anything_else(tmp_path, call, answer, failure):
    out = attest(tmp_path, answers={call: answer})
    failed = [line for line in out.stdout.splitlines() if line.startswith("FAIL")]
    assert out.returncode == 1 and len(failed) == 1 and failure in failed[0], out.stdout + out.stderr


@pytest.mark.parametrize("answer", [[{"direction": "INGRESS"}], "ERROR"])
def test_checks_the_rules_inside_each_security_group(tmp_path, answer):
    out = attest(tmp_path, answers={"network nsg list": [{"id": "nsg1"}], "network nsg rules list": answer})
    assert out.returncode == 1 and "FAIL  found" in out.stdout and "network security groups" in out.stdout
