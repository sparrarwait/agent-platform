"""The record of every step, and the trial of three steps on rough epics (B272)."""

import json
import re
import tomllib
from pathlib import Path

import pytest

from agent_platform.evals import chain, epics

ROOT = Path(__file__).parents[1]


class Checker:
    """Stands in for the spelling checker, which only the Mac installs."""

    known = {"we", "need", "the", "optimize", "color", "learning", "page", "idea", "for", "and", "what"}
    mends = {"teh": "the", "optomize": "optimize", "learnign": "learning", "wnat": "what"}

    def __contains__(self, word):
        return word in self.known

    def correction(self, word):
        return self.mends.get(word)

    def candidates(self, word):
        return {self.mends[word]} if word in self.mends else None


def test_spelling_is_mended_as_british_and_names_are_left_alone():
    text = "Teh idea: we need to optomise the colour, optimise teh learnign page for FIDO and ServiceNow, envoy."
    found = epics.suggestions(text, Checker(), {"envoy": 3})
    assert dict(found) == {"teh": "the", "optomise": "optimise", "learnign": "learning"}
    assert epics.mended(text, found).startswith("The idea: we need to optimise the colour, optimise the learning page")


def reply(**said):
    return {"choices": [{"message": {"content": "Thinking.</think>" + json.dumps(said)}}]}


ITEMS = [{"id": "one", "text": "teh learnign page"}, {"id": "two", "text": "an idea", "own_first": True}]
MINE = "SECRET: my own objective, which no model may see"
DRAFT = "The learning page covers every concept"


def session(tmp_path, items=ITEMS, stop_after=None):
    """A whole run, with a person who ticks what the model asked and rewords nothing."""
    asked, seen, said = [], [], []
    own = [MINE, ""]  # typed once, when asked for their own objectives

    def chat(body):
        seen.append(body["messages"][1]["content"])
        if "three short questions" in body["messages"][0]["content"]:
            return reply(questions=["Which page do you mean?"])
        return reply(objectives=[DRAFT])

    def ask(prompt):
        asked.append(prompt)
        assert len(asked) < 100, "asked for ever"
        if stop_after is not None and len(asked) > stop_after:
            raise KeyboardInterrupt
        if "USEFUL" in prompt:
            listed = [line for line in said if re.match(r"  \d\. Which page", line)]
            return listed[-1].split(".")[0].strip()
        if "Your answer" in prompt:
            return "the agents page"
        if prompt == "  > " and "One objective a line" in said[-1] and own:
            return own.pop(0)
        return ""

    def prompt(name):
        return (ROOT / "prompts/trial" / f"{name}.md").read_text()

    steps = [epics.Spelling(Checker(), {}, ask, said.append), epics.Questions(chat, prompt("questions"), ask, said.append),
             epics.Objectives(chat, prompt("objectives"), ask, said.append)]
    held = chain.run("epics", items, steps, tmp_path, said.append)
    return held, seen, said


def test_every_step_is_recorded_and_the_result_counts_the_marks(tmp_path):
    held, seen, said = session(tmp_path)
    kept = json.loads((tmp_path / "one.json").read_text())
    assert list(kept["steps"]) == ["spelling", "questions", "objectives"]
    for step in kept["steps"].values():
        assert {"input", "shown", "output", "check", "change", "seconds", "mark_seconds"} <= set(step)
    assert kept["steps"]["spelling"]["change"]["text"] == "the learning page"
    result = "\n".join(epics.report("m", held))
    assert "PASS  model questions useful: 2 of 2" in result
    assert "PASS  model against the fixed list: 2 to 0 of 6" in result
    assert "PASS  objectives kept with small edits: 2 of 2" in result
    assert "page" not in result, "the result is pasted, so it holds counts only"


def test_the_owners_own_objectives_come_first_and_no_model_sees_them(tmp_path):
    held, seen, said = session(tmp_path)
    assert held[1]["own"] == [MINE]
    assert not any("SECRET" in s for s in seen)
    order = [line for line in said if "Your own objectives first" in line or line.startswith("  objectives: working")]
    assert order[0].startswith("\n--- Your own objectives first")


def test_the_two_kinds_of_question_look_alike(tmp_path):
    _, _, said = session(tmp_path)
    assert not any("fixed" in line.lower() or "model" in line.lower() for line in said if re.match(r"  \d\. ", line))


def test_a_stopped_run_goes_on_and_keeps_what_was_marked(tmp_path):
    with pytest.raises(KeyboardInterrupt):
        session(tmp_path, stop_after=3)
    before = json.loads((tmp_path / "one.json").read_text())["steps"]["spelling"]
    held, _, _ = session(tmp_path)
    assert held[0]["steps"]["spelling"] == before


def test_a_record_is_never_reused_for_other_words(tmp_path):
    chain.records("epics", ITEMS, tmp_path)
    with pytest.raises(chain.ChainError):
        chain.records("epics", [{"id": "one", "text": "something else"}], tmp_path)
    with pytest.raises(chain.ChainError):
        chain.records("epics", [{"id": "../out", "text": "x"}], tmp_path)


def test_an_answer_that_is_not_a_list_of_sentences_is_recorded_as_unusable():
    assert epics.put(lambda _: reply(questions="Why?"), "s", "u", "questions", 3)[0] == []
    assert epics.put(lambda _: reply(questions=["Why?", "Why?", "How?"]), "s", "u", "questions", 3) == (["Why?", "How?"], "usable")


def test_the_runner_knows_nothing_about_epics():
    assert not re.search("epic|objective|question|spelling", (ROOT / "src/agent_platform/evals/chain.py").read_text(), re.I)


def test_the_spelling_checker_is_locked_with_its_hash():
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    found = next(p for p in lock["package"] if p["name"] == "pyspellchecker")
    assert all(w["hash"].startswith("sha256:") for w in found["wheels"])
