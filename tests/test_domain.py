"""Judging an idea with facts that code picked out for it, and the trial of it (B271)."""

import json
from pathlib import Path

import pytest
import yaml

from agent_platform.evals import path
from agent_platform.pages import domain

ROOT = Path(__file__).parents[1]
ONE = {"id": "i01", "idea": "Give every agent its own limit on how often it can ask the local model"}
IDEA = ONE["idea"]


@pytest.fixture(scope="module")
def trial():
    return path.Trial(ROOT, "gateway")


def reply(**said):
    return {"choices": [{"message": {"content": "Some thinking.</think>" + json.dumps(said)}}]}


def test_every_card_is_about_a_real_entry_and_a_real_decision(trial):
    decided = (ROOT / "DECISIONS.md").read_text()
    named = [d for c in trial.domain["cards"] for d in c["decisions"]] + [p["decision"] for p in trial.domain["principles"]]
    assert all(f"\n| {d} |" in decided for d in named)
    assert set(trial.cards) <= {e["id"] for e in trial.entries}


@pytest.mark.parametrize("change", [
    lambda d: d["cards"][0].update(id="no-such-entry"),
    lambda d: d["cards"].append(d["cards"][0]),
    lambda d: d["cards"][0].update(does_not=[]),
    lambda d: d["cards"][0]["examples"][0].update(answer="perhaps: who knows"),
    lambda d: d.pop("purpose"),
])
def test_a_domain_file_with_a_mistake_in_it_is_refused(change, trial, tmp_path):
    data = yaml.safe_load((ROOT / "config/domains/gateway.yaml").read_text())
    change(data)
    (tmp_path / "d.yaml").write_text(yaml.safe_dump(data))
    with pytest.raises(domain.DomainError):
        domain.load(tmp_path / "d.yaml", [e["id"] for e in trial.entries])


def close(trial, one=ONE):
    return domain.find_by_card(one["idea"], trial.shown(one), trial.cards, 7)


def test_an_entry_can_be_found_by_what_its_card_says(trial):
    assert "gateway" not in [e["id"] for _, e in domain.find(IDEA, trial.entries, 5)]
    assert close(trial)[0]["id"] == "gateway"


def test_the_model_finds_by_meaning_and_code_adds_its_own(trial):
    found = domain.find_for_pack(lambda _: reply(entries=["telemetry", "journal", "made-up"]), "", IDEA, trial.entries, trial.cards)
    assert [e["id"] for e in found][:3] == ["telemetry", "journal", "gateway"]
    alone = domain.find_for_pack(lambda _: reply(nothing=1), "", IDEA, trial.entries, trial.cards)
    assert alone == domain.find_by_card(IDEA, trial.entries, trial.cards)


def test_code_alone_says_have_or_new(trial):
    assert domain.by_words("A nightly check of every part for known security flaws", trial.entries).on == "patching"
    assert domain.by_words("Bake sourdough", trial.entries).answer == "new"


def test_what_the_model_reads_is_complete_and_fits(trial):
    asked = trial.questions(ONE, close(trial))
    assert "Does not: Limit how much or how often" in asked["cards"]
    assert all(IDEA in text and "kill-switch:" in text and "{" not in text for text in asked.values())
    # Four characters a token is about right for English, and the Mac's window has to hold the reasoning too.
    assert len(asked["cards"]) / 4 < 2000
    assert len(asked["page"]) / 4 < 5000


def test_a_past_correction_on_the_same_idea_is_never_shown():
    past = [{"idea": IDEA, "answer": "extend: THE ANSWER"}, {"idea": "Limit how often an agent can ask Claude", "answer": "extend: a like one"},
            {"idea": "Bake sourdough", "answer": "new: unlike"}]
    shown = path.Trial(ROOT, "gateway", past).questions(ONE, [])["cards"]
    assert "a like one" in shown
    assert "THE ANSWER" not in shown
    assert "sourdough" not in shown


@pytest.mark.parametrize(("said", "answer", "on", "rule"), [
    ({"answer": "extend", "on": "gateway", "rule": "", "reason": "It counts none."}, "extend", "gateway", ""),
    ({"answer": "New", "on": "gateway", "rule": "", "reason": "Nothing does it."}, "new", "", ""),
    ({"answer": "against", "on": "", "rule": "kill-switch", "reason": "It turns it off."}, "against", "", "kill-switch"),
])
def test_an_answer_is_read(said, answer, on, rule, trial):
    got = domain.judge(lambda _: reply(**said), "", "", trial.entries, trial.rules)
    assert (got.answer, got.on, got.rule) == (answer, on, rule)


@pytest.mark.parametrize("said", [
    {"answer": "have", "on": "made-up", "rule": "", "reason": "x"},
    {"answer": "have", "on": "", "rule": "", "reason": "x"},
    {"answer": "against", "on": "", "rule": "", "reason": "x"},
    {"answer": "new", "on": "", "rule": "", "reason": ""},
    {"answer": "yes"},
])
def test_an_answer_that_names_nothing_real_is_unsure(said, trial):
    assert domain.judge(lambda _: reply(**said), "", "", trial.entries, trial.rules).answer == "unsure"


def test_a_hidden_entry_is_shown_nowhere(trial):
    one = ONE | {"hide": ["gateway"]}
    asked = trial.questions(one, close(trial, one))
    assert all("gateway (running)" not in text and "Slow an agent down" not in text for text in asked.values())
    with pytest.raises(ValueError, match="no real entry"):
        trial.questions(ONE | {"hide": ["gatway"]}, [])


class Model:
    asked = 0

    def __init__(self, *_, **__):
        pass

    def weights(self):
        return "org/fake"

    def chat(self, _):
        Model.asked += 1
        return reply(entries=["journal"], answer="new", on="", rule="", reason="Nothing does it.")


def test_everything_a_review_needs_is_kept(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(path, "LocalModel", Model)
    (tmp_path / "ideas.json").write_text(json.dumps({"ideas": [{"id": "i01", "idea": IDEA}]}))
    argv = [str(tmp_path / "ideas.json"), "--root", str(ROOT), "--kept", str(tmp_path / "kept")]
    assert path.main(argv) == 0
    assert path.main(argv) == 0
    assert Model.asked == 4, "two to find and two to judge, and a second run asks nothing again"
    (kept,) = [json.loads(line) for line in (tmp_path / "kept/gateway--org--fake.jsonl").read_text().splitlines()]
    assert all(IDEA in kept[way]["question"] and kept[way]["reason"] for way in path.WAYS)
    assert len(kept["replies"]) == 4
    assert "gateway" in kept["found"]
    printed = capsys.readouterr().out
    assert '"id": "i01"' in printed
    assert "What must never happen" not in printed
