"""scripts/oci-retention-test.sh against a stand-in for the oci CLI (B37, B132).

Only a refusal by the retention rule passes: being signed out or lacking permission also
stops a delete, and proves nothing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "oci-retention-test.sh"

pytestmark = pytest.mark.skipif(not shutil.which("jq"), reason="jq not installed")

STUB = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
state = Path(os.environ["STATE"])
objects = json.loads(state.read_text())
verb, args = sys.argv[3], sys.argv[4:]
opt = lambda name: args[args.index(name) + 1]
assert opt("--bucket-name") == "platform-backups"
if verb == "list":
    # As the real CLI answers: no "data" at all when nothing matches.
    print(json.dumps({"prefixes": []} | ({"data": [{"name": n} for n in objects]} if objects else {})))
    sys.exit()
name = opt("--name")
assert name.startswith("drill/retention-test-"), "never touch a real backup"
if verb == "head":
    sys.exit(name not in objects)
if verb == "put" and name not in objects:
    state.write_text(json.dumps(objects + [name]))
    sys.exit()
if os.environ["ANSWER"]:
    sys.exit(os.environ["ANSWER"])
if verb == "delete":
    state.write_text(json.dumps([n for n in objects if n != name]))
"""

RULE = 'ServiceError: {"code": "RetentionRuleViolation", "status": 403}'  # as Oracle answered on 22 Dec 2026


def name(days_ago: int) -> str:
    return f"drill/retention-test-{datetime.now(UTC) - timedelta(days=days_ago):%Y%m%d}.txt"


def run(tmp_path, objects=(), answer=RULE):
    stub, state = tmp_path / "oci", tmp_path / "state.json"
    stub.write_text(STUB)
    stub.chmod(0o755)
    state.write_text(json.dumps(list(objects)))
    env = os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "STATE": str(state), "ANSWER": answer}
    done = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout, json.loads(state.read_text())


def test_passes_when_the_rule_refuses_both(tmp_path):
    code, out, objects = run(tmp_path)
    assert code == 0 and out.count("PASS") == 3, out
    assert objects == [name(0)]


def test_reuses_a_file_that_is_still_protected(tmp_path):
    code, out, objects = run(tmp_path, [name(40), name(5)])
    assert code == 0 and "Created" not in out and name(5) in out
    assert objects == [name(40), name(5)]


def test_reuses_the_first_file_made_by_hand(tmp_path):
    by_hand = name(1).replace(".txt", "T170852Z.txt")
    code, _, objects = run(tmp_path, [by_hand])
    assert code == 0 and objects == [by_hand]


def test_makes_a_new_file_when_the_last_one_is_too_old(tmp_path):
    code, _, objects = run(tmp_path, [name(29)])
    assert code == 0 and objects == [name(29), name(0)]


def test_fails_when_oracle_allows_it(tmp_path):
    code, out, _ = run(tmp_path, answer="")
    assert code == 1 and "Oracle allowed deletion" in out and "Oracle allowed overwriting" in out


def test_being_signed_out_or_not_permitted_is_not_a_pass(tmp_path):
    code, out, _ = run(tmp_path, answer='ServiceError: {"status": 404, "code": "NotAuthorizedOrNotFound"}')
    assert code == 1 and "status:404" in out and "Oracle refused" not in out
