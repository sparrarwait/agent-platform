"""Answering from a domain's file one part at a time (B278)."""

import json
from pathlib import Path

from agent_platform.evals import harness, one_part, private

ROOT = Path(__file__).parents[1]


def made(tmp_path):
    return one_part.job(ROOT, ROOT / "prompts", private.Marks(tmp_path))


class Model:
    """Picks nothing, and says yes to the first part it is shown unless told never to."""

    def __init__(self, yes):
        self.yes, self.shown = yes, []

    def chat(self, body):
        system, user = (m["content"] for m in body["messages"])
        self.shown.append(user)
        if "Name the parts" in system:
            said = {"parts": ["principle-B150", "no-such-part"]}
        else:
            said = {"answers": True, "answer": "Only the owner."} if self.yes else {"answers": False}
        return {"choices": [{"message": {"content": json.dumps(said)}}]}


def test_there_are_enough_questions_and_the_new_ones_are_held_back(tmp_path):
    job = made(tmp_path)
    assert len(job.cases) >= 50 and sum(not c.parts for c in job.cases) >= 10
    assert job.hidden == {c.id for c in job.cases if c.id.startswith("f")} and len(job.hidden) == 40


def test_it_is_left_out_of_a_run_unless_named(tmp_path):
    assert made(tmp_path).only_when_named
    assert all(not j.only_when_named for j in harness.jobs(ROOT / "config", ROOT / "prompts"))


def test_each_part_is_asked_about_by_itself_and_the_first_yes_wins(tmp_path):
    job = made(tmp_path)
    case = job.cases[0]
    model = Model(yes=True)
    result = job.run(case, model)
    assert len(model.shown) == 2 and "[principle" not in model.shown[1]
    assert result.failed == (private.NOT_MARKED,), "right part, so the wording goes to Claude"


def test_saying_it_does_not_know_is_unsure_where_the_file_answers_and_right_where_not(tmp_path):
    job = made(tmp_path)
    answerable = next(c for c in job.cases if c.parts)
    unanswerable = next(c for c in job.cases if not c.parts)
    assert harness.mark_of(job.run(answerable, Model(yes=False)).failed) == "unsure"
    assert job.run(unanswerable, Model(yes=False)).failed == ()
    assert harness.mark_of(job.run(unanswerable, Model(yes=True)).failed) == "wrong"


def test_the_model_is_never_shown_the_right_answer_and_claude_marks_it(tmp_path):
    job = made(tmp_path)
    for case in job.cases[:5]:
        model = Model(yes=False)
        job.run(case, model)
        assert not any("A right answer" in s for s in model.shown)
    marks = private.Marks(tmp_path / "new")
    other = one_part.job(ROOT, ROOT / "prompts", marks)
    other.run(other.cases[0], Model(yes=True))
    assert marks.write().read_text().count('"answer": "Only the owner."') == 1


def test_the_local_model_file_has_its_own_questions_with_half_held_back(tmp_path):
    """B278."""
    job = one_part.job(ROOT, ROOT / "prompts", private.Marks(tmp_path), "local-model")
    assert job.name == "local-model-questions" and job.only_when_named
    assert len(job.cases) == 40 and sum(not c.parts for c in job.cases) == 10
    assert job.hidden == {c.id for c in job.cases if c.id.startswith("m")} and len(job.hidden) == 20
    assert job.run(job.cases[0], Model(yes=False)).failed, "it can be run on a file that explains itself"
