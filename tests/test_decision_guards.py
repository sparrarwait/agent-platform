"""Guards for decisions that had no test of their own (found in the 7 Dec 2026 decision review).

Each test names the decision it enforces. They read config files as text on purpose: the
point is to fail a pull request that quietly reverses a decision, not to re-test the tools.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def test_b12_every_free_scanner_still_runs_in_ci():
    text = "\n".join(p.read_text() for p in WORKFLOWS)
    expected = ["gitleaks", "semgrep", "osv-scanner", "trivy", "zizmor", "actionlint", "scorecard", "codeql"]
    missing = [tool for tool in expected if tool not in text.lower()]
    assert not missing, f"B12: scanners no longer run in CI: {missing}"


def test_b13_no_workflow_uses_a_self_hosted_runner():
    offenders = []
    for path in WORKFLOWS:
        jobs = (yaml.safe_load(path.read_text()) or {}).get("jobs", {})
        for name, job in jobs.items():
            runs_on = job.get("runs-on", "")
            labels = runs_on if isinstance(runs_on, list) else [runs_on]
            if any("self-hosted" in str(label) for label in labels):
                offenders.append(f"{path.name}:{name}")
    assert not offenders, f"B13: self-hosted runners would run PR code at home: {offenders}"


def test_b14_b23_repository_settings_code_keeps_the_agreed_settings():
    tf = (ROOT / "infra" / "github" / "main.tf").read_text()
    required = {
        "B14 public repository": r'visibility\s*=\s*"public"',
        "B23 squash merges allowed": r"allow_squash_merge\s*=\s*true",
        "B23 merge commits off": r"allow_merge_commit\s*=\s*false",
        "B23 rebase merges off": r"allow_rebase_merge\s*=\s*false",
        "B23 secret scanning": r"secret_scanning\s*\{",
        "B23 push protection": r"secret_scanning_push_protection\s*\{",
        "B23 Dependabot security updates": r'resource\s+"github_repository_dependabot_security_updates"',
    }
    missing = [label for label, pattern in required.items() if not re.search(pattern, tf)]
    assert not missing, f"infra/github no longer sets: {missing}"


def test_b19_oci_budget_tripwire_stays_at_one_dollar_with_alerts():
    variables = (ROOT / "infra" / "oci" / "variables.tf").read_text()
    budget = (ROOT / "infra" / "oci" / "budget.tf").read_text()
    default = re.search(r'variable\s+"budget_usd"\s*\{[^}]*default\s*=\s*([\d.]+)', variables)
    assert default and float(default.group(1)) <= 1, "B19: the budget tripwire must stay at $1 or less"
    kinds = set(re.findall(r'\btype\s*=\s*"(ACTUAL|FORECAST)"', budget))
    assert kinds == {"ACTUAL", "FORECAST"}, (
        "B19: the tripwire needs both an actual and a forecast alert"
    )
