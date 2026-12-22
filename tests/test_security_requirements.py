"""The scanner's own packages keep their security fixes (B12).

Semgrep pins versions of `mcp` and `wcmatch` with known vulnerabilities, so
requirements/security-overrides.txt replaces those pins. Recompiling security.txt without
the overrides, as an automatic update could, would quietly bring the old versions back.
"""

import re

from test_repo_hygiene import ROOT

PIN = re.compile(r"^([a-z0-9][a-z0-9._-]*)==([^\s\\;]+)", re.MULTILINE)
REQUIREMENTS = ROOT / "requirements"


def pins(name: str) -> dict[str, str]:
    return dict(PIN.findall((REQUIREMENTS / name).read_text()))


def test_security_requirements_use_every_override():
    overrides = pins("security-overrides.txt")
    installed = pins("security.txt")
    assert overrides, "no overrides left: delete security-overrides.txt and this test"
    assert {name: installed.get(name) for name in overrides} == overrides, (
        "re-run the uv command at the top of requirements/security.txt, with its --override"
    )


def test_ci_installs_the_scanners_without_resolving_dependencies():
    # The overrides break Semgrep's declared limits, so pip's resolver would refuse them.
    workflow = (ROOT / ".github/workflows/security.yml").read_text()
    installs = [line for line in workflow.splitlines() if "requirements/security.txt" in line]
    assert installs
    for line in installs:
        assert "--require-hashes --no-deps" in line, line
