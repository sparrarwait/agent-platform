"""The roadmap's Analyse button: what code accepts from the model, and the harness cases (B268)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_platform.evals import analyse as evals
from agent_platform.pages import analyse

ROOT = Path(__file__).resolve().parent.parent
CASES = evals.load(ROOT / "config" / "analyse-eval.yaml")


def said(verdict: str, item: str = "", why: str = "Because.") -> str:
    return "thinking</think>" + json.dumps({"verdict": verdict, "item": item, "why": why})


@pytest.mark.parametrize("answer", [
    "add it", "{}", said("maybe"), said("have"), said("have", "made-up"), said("replace", "patching"),
    said("add", why="  ")])
def test_code_refuses_a_choice_that_cannot_be_true(answer):
    got, problem = analyse.read(answer, CASES[0].items)
    assert got is None and problem


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_a_right_answer_passes_and_a_wrong_one_says_what_it_wanted(case):
    assert evals.mark(case, said(case.verdict, case.item)) == []
    wrong = "not_now" if case.verdict == "add" else "add"
    assert "wanted" in evals.mark(case, said(wrong))[0]


def test_the_model_is_given_the_roadmap_and_asked_to_think():
    sent = []

    class Model:
        def chat(self, body):
            sent.append(body)
            return {"choices": [{"message": {"content": said(CASES[0].verdict, CASES[0].item)}}]}

    assert evals.run_case(CASES[0], Model(), "system").failed == ()
    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": True}
    assert "digest-ratings (built)" in sent[0]["messages"][1]["content"]


def test_code_reads_a_parked_item_as_not_for_now():
    case = next(c for c in CASES if c.id == "trade-alone")
    answer = said("have", "real-money")
    assert evals.mark(case, answer) and evals.mark(case, answer, harness=True) == []
