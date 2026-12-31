"""Do the tests notice faults in risky code? (B428)"""

import ast
import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fault_check", ROOT / "scripts/fault_check.py")
check = importlib.util.module_from_spec(spec)
sys.modules["fault_check"] = check  # its dataclass looks itself up here
spec.loader.exec_module(check)
CONFIG = yaml.safe_load((ROOT / check.CONFIG).read_text())
RISKY = ("investment", "identity", "appliance", "agents/execution", "agents/mailgate", "host/mailgate.py",
         "pages/mail.py", "pages/notice.py", "journal.py", "platformd.py", "tax_check.py")

CODE = '''def may_send(said, count):
    if said == "no" or count > 5:
        return False
    return True


def total(price, fee):
    # £ and … take more than one byte
    return price + fee  # "£"
'''


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src/gate.py").write_text(CODE)
    monkeypatch.setattr(check, "ROOT", root)
    return root


DIFF = "diff --git a/src/agent_platform/journal.py b/src/agent_platform/journal.py\n+++ b/src/agent_platform/journal.py\n@@ -1 +1 @@\n+a\n"
PARTS = [{"name": "Gate", "code": ["src/gate.py"], "tests": ["test_gate.py"]}]


def missed(root, tests, lines=frozenset(range(1, 20))):
    (root / "tests/test_gate.py").write_text("from gate import may_send, total\n\n\ndef test_it():\n" + tests)
    found = check.faults("src/gate.py", CODE, set(lines))
    return check.try_all(found, PARTS, 60)[0]


def test_a_fault_no_test_notices_is_found(repo):
    whole = "    assert not may_send('no', 1) and not may_send('yes', 6) and may_send('yes', 1)\n"
    left = missed(repo, whole + "    total(1, 2)\n")
    assert [(f.line, f.was, f.now) for f in left] == [(9, "price + fee", "price - fee")], "run, and never checked"
    assert missed(repo, whole + "    assert total(1, 2) == 3\n") == []
    assert (repo / "src/gate.py").read_text() == CODE, "the faults are only ever made in a copy"


def test_tests_that_already_fail_prove_nothing(repo):
    with pytest.raises(check.TestsFail, match="before any fault"):
        missed(repo, "    assert total(1, 2) == 4\n")


def test_each_fault_changes_one_thing_on_a_line_that_was_asked_for():
    found = check.faults("src/gate.py", CODE, {9})
    assert len(found) == 1 and "return (price - fee)  # \"£\"" in found[0].text
    for f in check.faults("src/gate.py", CODE, set(range(1, 20))):
        ast.parse(f.text)
        assert len(set(f.text.splitlines()) ^ set(CODE.splitlines())) == 2


@pytest.mark.parametrize(("line", "faults"), [
    ("ok = a < b", 1), ("ok = a < b  # fault ok: both are always equal", 0), ("ok = a < b  # fault ok:", 1),
    ("name = 'a' + b", 0), ("ok = not a", 1), ("if __name__ == '__main__': run()", 0), ("ok = a if b else c", 1),
])
def test_what_counts_as_a_fault(line, faults):
    assert len(check.faults("x.py", line + "\n", {1})) == faults


def test_only_added_and_altered_lines_are_tried():
    diff = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -3 +3 @@ def a\n-x\n+y\n@@ -10,0 +11,2 @@\n+a\n+b\n@@ -20,4 +22,0 @@\n-gone\n"
    gone = "diff --git a/y.py b/y.py\n--- a/y.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    assert check.changed_lines(diff + gone) == {"x.py": {3, 11, 12}}


def test_it_advises_until_its_date_and_then_blocks(monkeypatch, capsys, tmp_path):
    fault = check.Fault("src/agent_platform/journal.py", 1, "a", "b", "")
    monkeypatch.setattr(check, "faults", lambda *_: [fault])
    monkeypatch.setattr(check, "try_all", lambda *_: ([fault], 1))
    monkeypatch.setattr(check.subprocess, "run", lambda *a, **k: type("Done", (), {"stdout": DIFF}))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    day = CONFIG["blocks_from"]
    assert check.main([], today=day - dt.timedelta(days=1)) == 0
    assert "::warning file=" in capsys.readouterr().out and "advice" in (tmp_path / "summary").read_text()
    assert check.main([], today=day) == 1
    assert "::error file=" in capsys.readouterr().out


def test_it_says_when_time_ran_out():
    assert "no time for 3 more" in check.report([], 2, 5, True)


def test_every_risky_file_is_covered():
    base = ROOT / "src/agent_platform"
    for name in RISKY:
        for path in [base / name] if name.endswith(".py") else (base / name).rglob("*.py"):
            assert check.part_for(path.relative_to(ROOT).as_posix(), CONFIG["parts"]), path
    for part in CONFIG["parts"]:
        assert all((ROOT / c).exists() for c in part["code"]), part["name"]
        assert all((ROOT / "tests" / t).is_file() for t in part["tests"]), part["name"]


def test_it_runs_inside_the_compulsory_test_check():
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["test"]
    step = next(s for s in job["steps"] if "fault_check.py" in s.get("run", ""))
    assert "continue-on-error" not in step and job["timeout-minutes"] * 60 >= CONFIG["seconds"] * 3
