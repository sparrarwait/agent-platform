"""The list of SonarQube findings we have judged, and what marks them (B248)."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELD = json.loads((ROOT / "config/sonar-reviews.json").read_text())


@pytest.fixture(scope="module")
def reviews():
    spec = importlib.util.spec_from_file_location("sonar_reviews", ROOT / "scripts/sonar_reviews.py")
    made = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(made)
    return made


def test_every_review_names_its_findings_and_says_why(reviews):
    seen: list[str] = []
    for review in HELD["reviews"]:
        assert review["verdict"] in reviews.VERDICTS and len(review["reason"]) > 20
        assert review["findings"]
        seen += review["findings"]
    assert len(seen) == len(set(seen)), "a finding is listed twice"


def _site(sent):
    def call(path, form, key):
        if form:
            sent.append((form, key))
            return {}
        issues = [{"key": k, "rule": "r", "component": "p:f.py", "line": 1} for k in ("listed", "new")]
        return {"issues": issues, "paging": {"total": 2}}
    return call


LIST = {"project": "p", "reviews": [{"verdict": "accept", "reason": "why", "findings": {"listed": "f", "gone": "g"}}]}


def test_only_what_is_listed_and_still_open_is_marked(reviews):
    sent, said = [], []
    assert reviews.apply(LIST, "k", _site(sent), said.append) == 0
    assert sent == [({"issue": "listed", "transition": "accept", "comment": "why"}, "k")]
    assert "1 open findings are not in the list" in said[1]


def test_without_a_key_nothing_is_changed(reviews):
    sent, said = [], []
    assert reviews.apply(LIST, "", _site(sent), said.append) == 0
    assert sent == [] and said[0].startswith("Would mark 1")


def test_only_the_list_on_main_is_applied_and_the_key_stays_off_the_command_line():
    script = (ROOT / "scripts/sonar-reviews.sh").read_text()
    assert "git show origin/main:config/sonar-reviews.json" in script
    assert '-w | "$python"' in script


def test_an_install_marks_the_list_and_never_fails_for_it():
    from agent_platform.host import update

    ran, said = [], []

    class Shell:
        def run(self, command, **_):
            ran.append(command)
            return update.Done(1, "FAIL  x")

    update.mark_findings(Shell(), said.append)
    assert ran == [["scripts/sonar-reviews.sh", "--if-stored"]]
    assert "install is not affected" in said[0] and said[1] == "FAIL  x"
    script = (ROOT / "scripts/sonar-reviews.sh").read_text()
    assert script.index("--if-stored") < script.index("add-generic-password"), "an install never asks for the key"
