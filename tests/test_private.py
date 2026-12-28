"""Cases kept outside the repository, and Claude's marks of written answers (B275, B276)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_platform.evals import harness, ops, private

ROOT = Path(__file__).resolve().parent.parent
PROMPTS = ROOT / "prompts"
LOOP = {"trigger": "a harness run", "check": "code and Claude", "tries": 1, "hands_over": "never"}
LIST = "- backups: A nightly copy to cloud storage\n- telegram: Messages to the phone\n\nThe idea: keep a copy in cloud storage"


class Says:
    def __init__(self, words: str) -> None:
        self.words = words

    def count_tokens(self, system: str, user: str) -> int:
        return 1

    def chat(self, body: dict) -> dict:
        return harness._reply(self.words)


def folder(tmp_path: Path, *cases: dict, rubric: bool = True) -> Path:
    job = {"system": "trial/objectives.md", "max_tokens": 300, "loop": LOOP, "cases": list(cases)}
    if rubric:
        job["rubric"] = "marking/objectives.md"
    (tmp_path / private.CASES).write_text(json.dumps({"version": 1, "jobs": {"restate": job}}))
    return tmp_path


def case(name: str, check: str, expected, **more) -> dict:
    return {"id": name, "message": LIST, "check": check, "expected": expected, **more}


def sat(path: Path, words: str) -> tuple[harness.Score, private.Marks]:
    found, marks = private.load(path, PROMPTS)
    claude = harness.Claude(Path("none"))
    return harness.sit(harness.private_job(found[0]), Says(words), 1, claude, lambda line: None), marks


def test_no_folder_means_no_jobs(tmp_path):
    assert private.load(tmp_path / "none", PROMPTS)[0] == []


def test_a_written_answer_waits_for_its_mark_and_then_counts(tmp_path):
    path = folder(tmp_path, case("a", "marked", ["a copy is kept"]))
    score, marks = sat(path, "a copy is kept")
    assert score.local.unmarked == 1 and score.local.right == score.local.wrong == 0 and not score.passes
    [waiting] = [json.loads(line) for line in marks.write().read_text().splitlines()]
    assert waiting["points"] == ["a copy is kept"] and waiting["answer"] == "a copy is kept"
    (path / private.MARKS).write_text(json.dumps({"key": waiting["key"], "passed": True, "why": ""}))
    score, marks = sat(path, "a copy is kept")
    assert score.local.right == 1 and score.passes and not marks.pending
    assert sat(path, "another answer")[0].local.unmarked == 1  # a mark is for one answer only


@pytest.mark.parametrize("words, right", [('{"entries": ["backups"]}', True), ('{"entries": ["backups", "telegram"]}', False),
                                          ('{"entries": []}', False), ("no idea", False)])
def test_entries_named(tmp_path, words, right):
    path = folder(tmp_path, case("a", "entries", {"must": ["backups"], "may": []}), rubric=False)
    assert sat(path, words)[0].passes is right


def test_no_ai_looks_the_words_up():
    assert private.closest_by_words(LIST) == '{"entries": ["backups"]}'


def test_a_hidden_case_is_counted_and_never_named(tmp_path):
    path = folder(tmp_path, case("secret-one", "equals", "yes", hidden=True), case("open-one", "equals", "yes"), rubric=False)
    text = harness.report("m", [sat(path, "no")[0]], 1)
    assert "open-one" in text and "secret-one" not in text and "hidden cases, never named: right 0 of 1" in text


def test_a_marked_case_needs_a_rubric(tmp_path):
    with pytest.raises(ops.CaseError):
        private.load(folder(tmp_path, case("a", "marked", ["x"]), rubric=False), PROMPTS)
