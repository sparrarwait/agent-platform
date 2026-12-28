"""Studying an idea in small steps (B270). The big test of it is closed (B274)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from agent_platform.evals import replay
from agent_platform.pages import study

ROOT = Path(__file__).resolve().parent.parent
ALL = yaml.safe_load((ROOT / "config" / "study-eval.yaml").read_text())["entries"]
PROMPTS = study.load_prompts(ROOT / "prompts" / "study")
ENTRIES = [
    {"id": "scout", "shelf": "running", "state": "running", "name": "The scout", "what": "Reads about AI."},
    {"id": "gate", "shelf": "running", "state": "running", "name": "The gate", "what": "Checks traffic."},
    {"id": "plan", "shelf": "roadmap", "state": "planned", "name": "The plan", "what": "Later."},
    {"id": "wait", "shelf": "roadmap", "state": "parked", "name": "Waiting", "what": "Not now."},
]
NO_RULE, NOTHING = {"rule": ""}, {"entries": []}
GATE, NONE = {"closest": "gate", "useful": ["scout"]}, {"closest": "", "useful": ["gate"]}
FOUND = [NO_RULE, NOTHING, {"entries": ["scout", "gate"]}]
HAVE, WIDEN, NEW = ({"fits": f} for f in study.FITS)


class Model:
    def __init__(self, *answers) -> None:
        self.answers, self.sent = list(answers), []

    def chat(self, body):
        self.sent.append(body)
        answer = self.answers.pop(0)
        return {"choices": [{"message": {"content": answer if isinstance(answer, str) else "<think>{a}</think>" + json.dumps(answer)}}]}


def ask(*answers):
    model = Model(*answers)
    got = study.study(model.chat, PROMPTS, "An idea", ENTRIES, {"money": "None."})
    assert not model.answers, "it stopped early"
    return got, model


@pytest.mark.parametrize(("answers", "verdict", "on", "sure"), [
    ([{"rule": "money"}], "against", "", True),
    ([NO_RULE, NOTHING, NOTHING], "add", "", True),
    ([*FOUND, NONE, NONE], "add", "", True),
    ([*FOUND, GATE, GATE, HAVE, HAVE], "have", "gate", True),
    ([*FOUND, GATE, GATE, NEW, NEW], "add", "", True),
    ([*FOUND, GATE, NONE, GATE, WIDEN, WIDEN, {"missing": "microservices"}], "widen", "gate", False),
    ([*FOUND, GATE, GATE, HAVE, WIDEN, HAVE], "have", "gate", False),
    ([*FOUND, GATE, GATE, HAVE, WIDEN, NEW], "unsure", "gate", True),
    ([*FOUND, GATE, NONE, {"closest": "scout"}], "unsure", "", True),
    ([NO_RULE, {"entries": ["wait"]}, NOTHING, {"closest": "wait"}, {"closest": "wait"}, HAVE, HAVE, {"missing": "all"}], "widen", "wait", True),
])
def test_code_puts_the_answer_together(answers, verdict, on, sure):
    got, _ = ask(*answers)
    assert got.verdict == verdict and got.on in (on, "") and (verdict == "unsure" or (got.on, got.sure) == (on, sure))


def test_each_vote_is_asked_in_another_order():
    got, model = ask(*FOUND, GATE, NONE, GATE, HAVE, HAVE)
    users = [b["messages"][1]["content"] for b in model.sent]
    assert users[3].index("The scout") < users[3].index("The gate") and users[4].index("The gate") < users[4].index("The scout")
    assert users[6].index("- have:") < users[6].index("- new:") and users[7].index("- new:") < users[7].index("- have:")
    assert got.useful == ["scout"]
    assert len({tuple(study.turned("abc", t)) for t in range(3)}) == 3


def test_what_is_missing_is_kept_and_none_is_no_answer():
    got, _ = ask(*FOUND, GATE, GATE, WIDEN, WIDEN, {"missing": "none"}, {"missing": "micro \n services"})
    assert got.missing == "micro services"


def test_an_entry_that_does_not_exist_is_never_named():
    got, model = ask(NO_RULE, NOTHING, {"entries": ["made-up"]}, {"entries": ["made-up", "gate"]}, {"closest": "made-up"}, GATE, GATE, HAVE, HAVE)
    assert got.on == "gate" and [b["chat_template_kwargs"]["enable_thinking"] for b in model.sent[2:5]] == [True, False, True]


def test_a_model_that_gives_nothing_usable_is_unsure_and_not_wrong_with_confidence():
    got, _ = ask("hm", "hm")
    assert got.verdict == "unsure"


def test_the_longest_question_fits_the_window():
    """The window is 8,192 tokens, and a token is rarely under three and a half characters of plain English."""
    for shelf in study.SHELVES:
        lines = "\n".join(study._line(e) for e in ALL if e["shelf"] == shelf)
        room = study.body("s", "u")["max_tokens"]
        assert (len(PROMPTS["find"]) + len(lines) + 1000) / 3.5 + room < 8192


@pytest.mark.parametrize(("said", "means"), [
    (None, ""), ("", ""), ("None of them", ""), ("empty id", ""), ([], ""), (17, "17"), ("[17]", "17"), ("17: The one", "17"),
])
def test_an_id_or_none_is_read_however_the_model_writes_it(said, means):
    assert study.id_or_none(said, ["17", "170"]) == means


@pytest.mark.parametrize("said", ["17 or 170", "1", "something else"])
def test_an_id_that_is_not_clear_is_not_guessed(said):
    with pytest.raises(ValueError, match="no one id"):
        study.id_or_none(said, ["17", "170"])


def test_a_model_server_that_restarts_does_not_end_the_night():
    class Restarting:
        down = 3

        def chat(self, _):
            self.down -= 1
            if self.down >= 0:
                raise replay.ModelGone("HTTP 503")
            return {"choices": []}

    waited, server = [], Restarting()
    assert replay.patiently(server, {}, print, waited.append) == {"choices": []} and waited == [60] * 3
    server.down = 99
    with pytest.raises(replay.ModelGone):
        replay.patiently(server, {}, print, waited.append)
