"""scripts/oci-attest.sh against a stand-in for the oci CLI.

The real CLI prints nothing at all for an empty list, so "none found" and "the call failed"
look alike unless the exit code is checked. A failed call must never pass a check.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "oci-attest.sh"

pytestmark = pytest.mark.skipif(not shutil.which("jq"), reason="jq not installed")

STUB = """#!/usr/bin/env python3
import json, os, sys
answers = json.loads(os.environ["OCI_ANSWERS"])
args = " ".join(sys.argv[1:])
match = max((k for k in answers if args.startswith(k)), key=len, default=None)
if match is None or answers[match] == "error":
    sys.exit("ServiceError")
if "platform-tfstate" in args or "platform-backups" in args:
    name = "platform-tfstate" if "platform-tfstate" in args else "platform-backups"
    answer = answers[match].get(name)
else:
    answer = answers[match]
if isinstance(answer, str):
    print(answer)
elif answer is not None:
    print(json.dumps({"data": answer}))
"""

RULE_30 = {"items": [{"display-name": "keep-30-days", "duration": {"time-amount": 30, "time-unit": "DAYS"}}]}

GOOD = {
    "iam compartment list": "compartment-id",
    "network security-list list": [{"ingress-security-rules": []}, {"ingress-security-rules": []}],
    "network nsg list": None,  # an empty list: the CLI prints nothing
    "network internet-gateway list": None,
    "network subnet list": [{"prohibit-public-ip-on-vnic": True}],
    "budgets budget budget list": [{"display-name": "free-tier-tripwire"}],
    "os ns get": "namespace",
    "os bucket get": {
        "platform-tfstate": {"public-access-type": "NoPublicAccess", "versioning": "Enabled"},
        "platform-backups": {"public-access-type": "NoPublicAccess", "versioning": "Disabled"},
    },
    "os retention-rule list": {"platform-backups": RULE_30},
    "os object-lifecycle-policy get": {"platform-backups": {"items": [
        {"action": "DELETE", "is-enabled": True, "time-unit": "DAYS", "time-amount": "90"}]}},
    "compute instance list": [{"display-name": "watchman"}],
    "events rule list": [{"display-name": "platform-alerts", "is-enabled": True}],
    "ons subscription list": [{"protocol": "EMAIL", "lifecycle-state": "ACTIVE"}],
}


def run(tmp_path, **changes) -> tuple[int, list[str]]:
    stub = tmp_path / "oci"
    stub.write_text(STUB)
    stub.chmod(0o755)
    answers = GOOD | {k.replace("_", " "): v for k, v in changes.items()}
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "OCI_ANSWERS": json.dumps(answers),
        "TF_VAR_tenancy_ocid": "tenancy-id",
    }
    done = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False)
    return done.returncode, [l for l in done.stdout.splitlines() if l.startswith("FAIL")]


def test_the_agreed_setup_passes(tmp_path):
    assert run(tmp_path) == (0, [])


def test_only_the_watchman_is_missing_after_the_first_apply(tmp_path):
    code, fails = run(tmp_path, **{"compute instance list": None})
    assert code == 1 and len(fails) == 1 and "watchman" in fails[0]


@pytest.mark.parametrize(
    "call, answer, expected",
    [
        ("network security-list list", [{"ingress-security-rules": [{"protocol": "6"}]}], "ingress rules in security"),
        ("network internet-gateway list", [{"id": "igw"}], "internet gateways"),
        ("network subnet list", [{"prohibit-public-ip-on-vnic": False}], "public IPs"),
        ("budgets budget budget list", None, "budget"),
        ("events rule list", [{"display-name": "platform-alerts", "is-enabled": False}], "alert rule"),
        ("ons subscription list", [{"protocol": "EMAIL", "lifecycle-state": "PENDING"}], "confirmed alert email"),
        ("os retention-rule list", {}, "retention"),
        ("os retention-rule list",
         {"platform-backups": {"items": [{"duration": {"time-amount": 7, "time-unit": "DAYS"}}]}}, "retention"),
        ("os object-lifecycle-policy get", {"platform-backups": {"items": []}}, "90-day delete rule"),
        ("os bucket get",
         GOOD["os bucket get"] | {"platform-backups": {"public-access-type": "ObjectRead"}}, "platform-backups"),
        ("os bucket get",
         GOOD["os bucket get"] | {"platform-tfstate": {"public-access-type": "NoPublicAccess", "versioning": "Disabled"}},
         "platform-tfstate"),
    ],
)
def test_drift_is_reported(tmp_path, call, answer, expected):
    code, fails = run(tmp_path, **{call: answer})
    assert code == 1 and len(fails) == 1 and expected in fails[0], fails


def test_an_ingress_rule_in_a_network_security_group_is_reported(tmp_path):
    code, fails = run(tmp_path, **{"network nsg list": [{"id": "nsg"}], "network nsg rules list": [{"id": "rule"}]})
    assert code == 1 and len(fails) == 1 and "network security groups" in fails[0]


@pytest.mark.parametrize("call", [k for k in GOOD if k not in {"os ns get"}])
def test_a_failed_call_never_passes(tmp_path, call):
    code, fails = run(tmp_path, **{call: "error"})
    assert code != 0 and fails, f"{call} failed but the script passed"
