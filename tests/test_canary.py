"""Canary: prove the secret scanner actually fires (decision B21).

A scanner that has silently stopped working looks identical to a clean repository.
This test plants a fake credential in a temporary directory, never in the repo, and
requires gitleaks to report it. The fake key is assembled at runtime so the repository
itself never contains a secret-shaped string.
"""

from __future__ import annotations

import os
import secrets
import shutil
import string
import subprocess
from pathlib import Path

import pytest

GITLEAKS = shutil.which("gitleaks")
IN_CI = os.environ.get("CI") == "true"


def fake_github_token() -> str:
    # A random string in GitHub's personal access token format. It is generated fresh
    # each run, so it is never a real token and never appears in the repository.
    alphabet = string.ascii_letters + string.digits
    return "gh" + "p_" + "".join(secrets.choice(alphabet) for _ in range(36))


def scan(directory: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [GITLEAKS, "dir", str(directory), "--no-banner", "--redact", "--exit-code", "1"],
        capture_output=True,
        text=True,
    )


@pytest.fixture
def require_gitleaks():
    if GITLEAKS is None:
        if IN_CI:
            pytest.fail("gitleaks must be installed in CI; the canary cannot be skipped there")
        pytest.skip("gitleaks not installed (brew install gitleaks)")


def test_scanner_flags_a_planted_secret(tmp_path: Path, require_gitleaks):
    (tmp_path / "config.env").write_text(f"GITHUB_TOKEN={fake_github_token()}\n")
    result = scan(tmp_path)
    assert result.returncode == 1, (
        "gitleaks did not flag a planted GitHub token; the secret scanner is not working.\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


def test_scanner_passes_a_clean_directory(tmp_path: Path, require_gitleaks):
    (tmp_path / "notes.txt").write_text("nothing secret here\n")
    result = scan(tmp_path)
    assert result.returncode == 0, f"false positive on a clean file: {result.stdout}"
