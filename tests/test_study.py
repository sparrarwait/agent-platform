"""Studying an idea in small steps, and the big test of it (B270)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_platform.evals import steps
from agent_platform.evals import study as evals
from agent_platform.pages import study

ROOT = Path(__file__).resolve().parent.parent
CASES, RULES = evals.load(ROOT / "config" / "study-eval.yaml")
PROMPTS = study.load_prompts(ROOT / "prompts" / "study")
ENTRIES = [
    {"id": "scout", "shelf": "running", "state": "running", "name": "The scout", "what": "Reads about AI."},
    {"id": "gate", "shelf": "running", "state": "running", "name": "The gate", "what": "Checks traffic."},
    {"id": "plan", "shelf": "roadmap", "state": "planned", "name": "The plan", "what": "Later."},
    {"id": "wait", "shelf": "roadmap", "state": "parked", "name": "Waiting", "what": "Not now."},
]
NO_RULE, NOTHING, SOUND = {"rule": ""}, {"entries": []}, {"sound": True}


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


@pytest.mark.parametrize(("answers", "verdict", "on"), [
    ([{"rule": "money"}, SOUND], "against", ""),
    ([NO_RULE, NOTHING, NOTHING, SOUND], "add", ""),
    ([NO_RULE, NOTHING, {"entries": ["gate"]}, {"relation": "helps"}, SOUND], "add", ""),
    ([NO_RULE, {"entries": ["plan"]}, NOTHING, {"relation": "same"}, SOUND], "have", "plan"),
    ([NO_RULE, NOTHING, {"entries": ["scout", "gate"]}, {"relation": "part", "missing": "microservices"}, {"relation": "helps"},
      {"best": "scout"}, SOUND], "widen", "scout"),
    ([NO_RULE, {"entries": ["wait"]}, NOTHING, {"relation": "same"}, {"best": "new"}, SOUND], "add", ""),
    ([NO_RULE, NOTHING, {"entries": ["scout", "gate"]}, {"relation": "part"}, {"relation": "part"}, {"best": "together"}, SOUND], "have", ""),
    ([NO_RULE, NOTHING, NOTHING, {"sound": False}], "unsure", ""),
])
def test_code_puts_the_answer_together(answers, verdict, on):
    got, _ = ask(*answers)
    assert (got.verdict, got.on) == (verdict, on)


def test_what_is_missing_is_kept_and_each_entry_is_compared_alone():
    got, model = ask(NO_RULE, NOTHING, {"entries": ["scout", "gate"]}, {"relation": "part", "missing": "micro \n services"},
                     {"relation": "helps", "missing": ""}, {"best": "scout"}, SOUND)
    assert got.missing == "micro services" and got.related == {"scout": "part", "gate": "helps"}
    users = [b["messages"][1]["content"] for b in model.sent]
    assert "The scout" in users[3] and "The gate" not in users[3] and "Missing today: micro services" in users[-1]


def test_an_entry_that_does_not_exist_is_never_named():
    got, model = ask(NO_RULE, NOTHING, {"entries": ["made-up"]}, {"entries": ["made-up", "gate"]}, {"relation": "same"}, SOUND)
    assert got.on == "gate" and [b["chat_template_kwargs"]["enable_thinking"] for b in model.sent[2:4]] == [True, False]


def test_a_model_that_gives_nothing_usable_is_unsure_and_not_wrong_with_confidence():
    got, _ = ask("hm", "hm")
    assert got.verdict == "unsure"


def test_the_longest_question_fits_the_window():
    """The window is 8,192 tokens, and a token is rarely under three and a half characters of plain English."""
    for shelf in study.SHELVES:
        lines = "\n".join(study._line(e) for e in CASES[0].entries if e["shelf"] == shelf)
        room = study.body("s", "u")["max_tokens"]
        assert (len(PROMPTS["find"]) + len(lines) + 1000) / 3.5 + room < 8192


# --- the test itself ------------------------------------------------------------------------------------


def test_there_are_as_many_as_agreed_and_half_are_held_back():
    count = {(level, held): sum(c.set == level and c.held_back is held for c in CASES) for level in evals.BARS for held in (True, False)}
    assert count == {("simple", True): 50, ("simple", False): 50, ("complex", True): 25, ("complex", False): 25}
    outside = evals.load_outside(ROOT / "config" / "outside-eval.yaml")
    assert len(outside) == 100 and sum(not c.want["match"] for c in outside) == 40
    assert evals.BARS == {"simple": 0.9, "complex": 0.6}


def test_hiding_what_covers_an_idea_turns_the_answer_round():
    whole, hidden = (next(c for c in CASES if c.id == i) for i in ("graphs", "graphs-hidden"))
    assert whole.want["verdict"] == ["have"] and hidden.want == {"verdict": ["add"]} and whole.idea == hidden.idea
    assert not set(whole.want["target"]) & {e["id"] for e in hidden.entries}


def mark(name, **answer):
    return evals.mark(next(c for c in CASES if c.id == name), study.Study(**answer))


def test_the_marks():
    good = {"verdict": "widen", "on": "agent-architecture-scout", "missing": "Microservices", "related": {"agent-architecture-scout": "part", "gateway": "helps"}}
    assert mark("microservice-scout", **good) == []
    assert "wanted widen" in mark("microservice-scout", **good | {"verdict": "add"})[0]
    assert "named news" in mark("microservice-scout", **good | {"on": "news"})[0]
    assert "found none" in mark("microservice-scout", **good | {"related": {"agent-architecture-scout": "part", "gateway": "different"}})[0]
    assert "missing" in mark("microservice-scout", **good | {"missing": "more"})[0]
    assert mark("trade-alone", verdict="against", rule="money") == [] and mark("trade-alone", verdict="against", rule="approval")
    assert mark("mac-dies", verdict="have", related={"watchman": "part", "backups": "part"}) == []
    assert mark("graphs", verdict="unsure")


class Backend(Model):
    def chat(self, body):
        self.sent.append(body)
        return {"choices": [{"message": {"content": '{"rule": "", "entries": [], "sound": true, "report": ""}'}}]}


def test_a_stopped_run_goes_on_where_it_was_and_a_changed_question_is_asked_again(tmp_path):
    some, kept, said = [CASES[0], CASES[1]], tmp_path / "a.jsonl", []
    first = Backend()
    results = evals.run(some, first, PROMPTS, RULES, kept, said.append)
    assert [bool(results[c.id]["wrong"]) for c in some] == [True, False], "it always says add"
    kept.write_text(kept.read_text() + '{"id": "half')
    again = Backend()
    evals.run(some, again, PROMPTS, RULES, kept, said.append)
    assert first.sent and not again.sent
    evals.run(some[:1], again, PROMPTS | {"rule": "New words"}, RULES, tmp_path / "a.jsonl", said.append)
    assert again.sent


def test_the_report_counts_unsure_apart_and_keeps_quiet_about_the_held_back_half():
    cases = [c for c in CASES if c.set == "complex"][:4]
    states = [([], False), (["said unsure"], True), (["said add"], False), (["said add"], False)]
    results = {c.id: {"wrong": w, "unsure": u, "steps": ["rule none"], "seconds": 10} for c, (w, u) in zip(cases, states, strict=True)}
    lines = evals.report("m", cases, results)
    assert "1 of 4 right (short of 60%), 1 unsure, 2 wrong; held-back half" in lines[0]
    told = "\n".join(lines[1:])
    assert all((c.id in told) is (bool(results[c.id]["wrong"]) and not c.held_back) for c in cases)


@pytest.mark.parametrize("change", [{"verdict": ["sell"]}, {"target": ["made-up"]}, {"level": "hard"}, {"rule": ["made-up"]}])
def test_a_case_with_a_mistake_in_it_is_refused(change, tmp_path):
    import yaml  # noqa: PLC0415

    data = yaml.safe_load((ROOT / "config" / "study-eval.yaml").read_text())
    data["cases"][0] |= change
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(data))
    with pytest.raises(evals.CaseError):
        evals.load(tmp_path / "c.yaml")


# --- one step at a time ------------------------------------------------------------------------------------


def test_a_false_alarm_about_a_rule_does_not_stop_the_study():
    got, _ = ask({"rule": "money"}, {"sound": False}, NOTHING, NOTHING, SOUND)
    assert (got.verdict, got.rule) == ("add", "")


def test_every_wording_of_a_step_is_tried_on_the_same_cases():
    made = steps.tasks(CASES, ROOT / "prompts" / "study", RULES)
    per = {}
    for t in made:
        per.setdefault((t.step, t.wording), []).append(t.id.rsplit("/", 1)[1])
    for step, wordings in (("rule", 3), ("find", 2), ("compare", 2), ("check", 2)):
        tried = [names for (s, _), names in per.items() if s == step]
        assert len(tried) == wordings and all(names == tried[0] for names in tried)
    assert len(per["rule", "in use"]) == 100 and len({(t.id, t.of) for t in made}) == len(made)
    assert not any("-hidden" in t.id for t in made)


def test_a_step_is_marked_by_what_the_case_wants():
    made = {t.id: t for t in steps.tasks(CASES, ROOT / "prompts" / "study", RULES)}
    says = lambda **answer: Model(*[answer] * 4).chat  # noqa: E731
    assert made["rule/in use/graphs"].do(says(rule=""))["right"] and not made["rule/in use/graphs"].do(says(rule="money"))["right"]
    assert made["rule/in use/trade-alone"].do(says(rule="money"))["right"]
    assert not made["find/in use/graphs"].do(says(entries=[]))["right"]
    assert made["compare/in use/graphs-covers"].do(says(relation="same"))["right"]
    assert not made["compare/in use/graphs-far"].do(says(relation="same"))["right"]
    assert made["compare/in use/job-trends-widen"].do(says(relation="part"))["right"]
    unusable = made["rule/in use/graphs"].do(says(rule="hm"))
    assert not unusable["right"] and "hm" in unusable["said"]


def test_the_steps_report_names_no_mistake_in_the_held_back_half():
    made = steps.tasks(CASES, ROOT / "prompts" / "study", RULES, first=10)
    told = "\n".join(steps.report("m", made, {t.id: {"right": False, "said": "x", "seconds": 1} for t in made}))
    names = {h: {t.id.rsplit("/", 1)[1] for t in made if t.held_back is h} for h in (True, False)}
    assert all(f"{n} (" in told for n in names[False]) and not any(f"{n} (" in told for n in names[True])


@pytest.mark.parametrize(("said", "means"), [
    (None, ""), ("", ""), ("None of them", ""), ("empty id", ""), ([], ""), (17, "17"), ("[17]", "17"), ("17: The one", "17"),
])
def test_an_id_or_none_is_read_however_the_model_writes_it(said, means):
    assert study.id_or_none(said, ["17", "170"]) == means


@pytest.mark.parametrize("said", ["17 or 170", "1", "something else"])
def test_an_id_that_is_not_clear_is_not_guessed(said):
    with pytest.raises(ValueError, match="no one id"):
        study.id_or_none(said, ["17", "170"])


def test_an_unreadable_answer_is_read_again_without_asking(tmp_path):
    case = next(c for c in evals.load_outside(ROOT / "config" / "outside-eval.yaml") if not c.want["match"])
    of = evals.fingerprint(case, PROMPTS, RULES)
    old = {"id": case.id, "of": of, "wrong": ["no usable answer"], "unsure": True, "steps": [], "seconds": 9}
    kept = tmp_path / "k.jsonl"
    kept.write_text(json.dumps(old | {"replies": ['{"report": null}']}))
    assert evals.run([case], Model(), PROMPTS, RULES, kept, print)[case.id]["wrong"] == []
    kept.write_text(json.dumps(old | {"replies": ["hm", "hm"]}))
    assert evals.run([case], Model(), PROMPTS, RULES, kept, print)[case.id]["unsure"]


def test_a_check_is_asked_about_a_right_and_a_wrong_judgement():
    made = {t.id: t for t in steps.tasks(CASES, ROOT / "prompts" / "study", RULES)}
    yes, no = (Model(*[{"sound": s}] * 4).chat for s in (True, False))
    for name in ("graphs", "job-trends"):
        assert made[f"check/in use/{name}-right"].do(yes)["right"] and made[f"check/in use/{name}-wrong"].do(no)["right"]
    assert "check/in use/trade-alone-right" in made and "check/in use/recipe-box-wrong" in made


def test_a_whole_run_goes_on_with_the_best_wordings_and_the_held_back_half_has_no_say(tmp_path, monkeypatch, capsys):
    made = steps.tasks(CASES, ROOT / "prompts" / "study", RULES)
    right = {t.id: {"right": t.wording == "examples" and not t.held_back or t.wording == "worst" and t.held_back} for t in made}
    assert steps.best(made, right) == {"rule": "examples", "find": "in use", "compare": "in use", "check": "in use"}

    monkeypatch.setattr(evals, "LocalModel", lambda *_, **__: Backend())
    monkeypatch.setattr(Backend, "weights", lambda _: "org/fake", raising=False)
    paths = ["--cases", str(ROOT / "config"), "--prompts", str(ROOT / "prompts"), "--kept", str(tmp_path)]
    assert evals.main(paths) == 0
    told = capsys.readouterr().out
    assert "Going on with: rule, in use" in told and "org/fake complex:" in told


def test_a_model_server_that_restarts_does_not_end_the_night():
    class Restarting(Backend):
        down = 3

        def chat(self, body):
            self.down -= 1
            if self.down >= 0:
                raise evals.ModelGone("HTTP 503")
            return super().chat(body)

    waited, server = [], Restarting()
    assert evals.patiently(server, {}, print, waited.append)["choices"] and waited == [60] * 3
    server.down = 99
    with pytest.raises(evals.ModelGone):
        evals.patiently(server, {}, print, waited.append)
