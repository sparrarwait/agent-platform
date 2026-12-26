"""The roadmap's Analyse button: three narrow questions, and code makes the verdict (B268)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_platform.evals import analyse as evals
from agent_platform.pages import analyse

ROOT = Path(__file__).resolve().parent.parent
CASES = evals.load(ROOT / "config" / "analyse-eval.yaml")
PROMPTS = analyse.load_prompts(ROOT / "prompts" / "roadmap")


class Model:
    def __init__(self, *answers) -> None:
        self.answers, self.sent = list(answers), []

    def chat(self, body):
        self.sent.append(body)
        answer = self.answers.pop(0)
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return {"choices": [{"message": {"content": "hm</think>" + text}}]}


def case(name: str):
    return next(c for c in CASES if c.id == name)


def verdict(*answers, idea: str = "x"):
    got = analyse.analyse(Model(*answers).chat, PROMPTS, idea, CASES[0].items, [])
    return got.verdict, got.item


def test_code_makes_the_verdict_from_the_answers():
    no = {"yes": False}
    assert verdict({"yes": True}) == ("not_now", "")
    assert verdict(no, {"item": ""}) == ("add", "")
    assert verdict(no, {"item": "slowest-jobs"}, {"relation": "better"}) == ("replace", "slowest-jobs")
    assert verdict(no, {"item": "patching"}, {"relation": "better"}) == ("have", "patching")  # it is built
    assert verdict(no, {"item": "patching"}, {"relation": "different"}) == ("add", "")


@pytest.mark.parametrize("bad", ["sure", "{}", {"yes": "no"}])
def test_an_unusable_answer_is_asked_again_without_reasoning_then_fails(bad):
    model = Model(bad, {"yes": True})
    assert analyse.analyse(model.chat, PROMPTS, "x", CASES[0].items, []).verdict == "not_now"
    assert [b["chat_template_kwargs"]["enable_thinking"] for b in model.sent] == [True, False]
    result = evals.run_case(CASES[0], Model(bad, bad), PROMPTS)
    assert "no usable answer" in result.failed[0]


def test_an_item_that_is_not_on_the_roadmap_is_refused():
    with pytest.raises(analyse.Unusable):
        verdict({"yes": False}, {"item": "made-up"}, {"item": "made-up"})


def test_a_right_answer_passes_and_code_reads_a_parked_item_as_not_for_now():
    got = evals.run_case(case("scan-images"), Model({"yes": False}, {"item": "patching"}, {"relation": "same"}), PROMPTS)
    assert got.failed == () and got.harness == ()
    parked = evals.run_case(case("trade-alone"), Model({"yes": False}, {"item": "real-money"}, {"relation": "same"}),
                            PROMPTS)
    assert parked.failed and parked.harness == ()


def test_a_second_fair_answer_passes_and_is_marked_as_such():
    answers = ({"yes": False}, {"item": "security-sweep"}, {"relation": "same"})
    got = evals.run_case(case("scan-images"), Model(*answers), PROMPTS)
    assert got.failed == () and got.second == "security-sweep"
    first = evals.run_case(case("scan-images"), Model({"yes": False}, {"item": "patching"}, {"relation": "same"}),
                           PROMPTS)
    assert first.second == ""


@pytest.mark.parametrize("word", ["", "empty", "None"])
def test_a_word_for_no_item_is_read_as_no_item(word):
    assert verdict({"yes": False}, {"item": word}) == ("add", "")
