"""A domain's file is looked at again when its code changes (B375)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def check():
    sys.path.insert(0, str(ROOT / "scripts"))  # it shares the reading of a description with roadmap_check
    try:
        spec = importlib.util.spec_from_file_location("context_check", ROOT / "scripts/context_check.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


def file(code, says="It works.", **more):
    return {"purpose": "p", "principles": [], "explains": [{"id": "x", "does": [says], "code": code}], **more}


GATE, SAFE = file(["src/gate"]), file(["src/gate/keys.py"], other_code=["src/locks"])


def ask(check, body="", changed=("src/gate/a.py",), author="sparrarwait", before=None, after=None):
    after = after or {"gateway": GATE, "security": SAFE}
    return check.problems(body, author, list(changed), before or {"gateway": GATE, "security": SAFE}, after)


def test_a_change_to_a_domains_code_asks_about_its_file(check):
    assert "gateway.yaml" in ask(check)[0]
    assert ask(check, "Words\n\nContext: Gateway still right because only a log line moved\n") == []
    for body in ("Context: gateway still right because", "Context: security still right because x", "Context: gateway",
                 "<!-- Context: gateway still right because x -->"):
        assert ask(check, body), body
    both = ("src/gate/a.py", "src/locks/b.py")
    assert ask(check, "Context: gateway, security still right because x", both) == []
    assert ask(check, "Context: gateway still right because x", both)
    assert ask(check, changed=["tests/a.py", "learn/plumbing.yaml", "src/gate/notes.md"]) == []
    assert ask(check, author="dependabot[bot]") == []


def test_the_closest_owner_is_asked(check):
    files = {"gateway": GATE, "security": SAFE}
    assert check.owners("src/gate/keys.py", files) == {"security"}
    assert check.owners("src/gate/other.py", files) == {"gateway"}
    assert check.owners("src/gateway.py", files) == set()


def test_listing_a_decision_is_not_reading_the_file(check):
    listed = {**GATE, "today": {"B1": "New."}, "owns": {"decisions": ["B1"]}}
    assert ask(check, after={"gateway": listed, "security": SAFE})
    assert ask(check, after={"gateway": file(["src/gate"], "It works another way."), "security": SAFE}) == []


def test_every_piece_of_code_belongs_to_a_domain(check):
    files = {f.stem: yaml.safe_load(f.read_text()) for f in (ROOT / "config/domains").glob("*.yaml")}
    listed = subprocess.run(["git", "ls-files", "src", "mac", "infra", "home", "apex"], cwd=ROOT, check=True,
                            capture_output=True, text=True).stdout.splitlines()
    homeless = [p for p in listed if not check.owners(p, files) and p != "src/agent_platform/__init__.py"
                and p != "src/agent_platform/agents/__init__.py"]
    assert not homeless, f"add to `other_code:` in one file in config/domains/: {homeless}"
    gone = [c for one in files.values() for c in one.get("other_code", []) if not (ROOT / c).exists()]
    assert not gone, f"`other_code:` names what isn't there: {gone}"


def test_github_asks_it_on_every_pull_request():
    steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["test"]["steps"]
    [step] = [s for s in steps if "context_check.py" in s.get("run", "")]
    assert "if" not in step and "continue-on-error" not in step
