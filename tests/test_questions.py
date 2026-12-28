"""Questions about one domain, answered from its file (B273)."""

import json
from pathlib import Path

import pytest

from agent_platform.evals import chain, questions

ROOT = Path(__file__).parents[1]


@pytest.fixture(scope="module")
def known():
    return questions.parts(ROOT)


@pytest.fixture(scope="module")
def items(known):
    return questions.load(ROOT / "config/gateway-questions.yaml", known)


def reply(said):
    return {"choices": [{"message": {"content": "Thinking.</think>" + json.dumps(said)}}]}


def test_there_are_twenty_questions_and_every_part_named_is_real(items, known, tmp_path):
    assert len(items) == 20 and sum(not i["parts"] for i in items) == 5
    bad = tmp_path / "q.yaml"
    bad.write_text("questions: [{id: a, question: b, parts: [nothing], expect: c}]")
    with pytest.raises(chain.ChainError):
        questions.load(bad, known)


def run(tmp_path, items, known, model, typed="y"):
    step = questions.Answer(model, "prompt", known, questions.cut_off(items, known), lambda _: typed, lambda _: None)
    return chain.run("q", items, [step], tmp_path, lambda _: None)


def perfect(items):
    by_text = {i["text"]: i for i in items}

    def chat(body):
        item = by_text[body["messages"][1]["content"].rsplit("The question:\n", 1)[1]]
        if not item["parts"]:
            return reply({"known": False})
        return reply({"known": True, "part": f"[{item['parts'][0]}]", "answer": item["expect"]})

    return chat


def test_a_model_that_is_right_passes_every_mark(tmp_path, items, known):
    lines = "\n".join(questions.report("m", run(tmp_path, items, known, perfect(items))))
    assert "PASS  answered right, with the right part: 15 of 15" in lines
    assert "PASS  said it didn't know when the file doesn't say: 5 of 5" in lines
    assert "PASS  model against plain look-up: 20 to" in lines


def test_an_answer_needs_the_right_part_and_the_owners_yes(tmp_path, items, known):
    made_up = run(tmp_path / "a", items, known, lambda _: reply({"known": True, "part": "no-such", "answer": "Yes."}))
    assert not any(questions.right(r, "model") for r in made_up)
    assert made_up[0]["steps"]["answer"]["check"] == "names a part that doesn't exist"
    refused = run(tmp_path / "b", items, known, perfect(items), typed="n")
    assert sum(questions.right(r, "model") for r in refused) == 5


def test_the_model_is_never_shown_the_right_answer(tmp_path, items, known):
    marked = [i | {"expect": i["expect"] and f"SENTINEL-{i['id']}"} for i in items]
    for record in run(tmp_path, marked, known, perfect(marked)):
        assert "SENTINEL" not in record["steps"]["answer"]["shown"]
