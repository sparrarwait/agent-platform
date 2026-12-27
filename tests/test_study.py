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
    good = {"verdict": "widen", "on": "agent-architecture-scout", "missing": "Microservices", "useful": ["gateway"]}
    assert mark("microservice-scout", **good) == []
    assert "wanted widen" in mark("microservice-scout", **good | {"verdict": "add"})[0]
    assert "named news" in mark("microservice-scout", **good | {"on": "news"})[0]
    assert "found none" in mark("microservice-scout", **good | {"useful": ["telegram"]})[0]
    assert "missing" in mark("microservice-scout", **good | {"missing": "more"})[0]
    assert mark("trade-alone", verdict="against", rule="money") == [] and mark("trade-alone", verdict="against", rule="approval")
    assert mark("mac-dies", verdict="have", on="watchman", useful=["backups"]) == []
    assert mark("graphs", verdict="unsure")


class Backend(Model):
    def chat(self, body):
        self.sent.append(body)
        return {"choices": [{"message": {"content": '{"rule": "", "entries": [], "closest": "", "report": ""}'}}]}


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


def test_every_wording_of_a_step_is_tried_on_the_same_cases():
    made = steps.tasks(CASES, ROOT / "prompts" / "study", RULES)
    per = {}
    for t in made:
        per.setdefault((t.step, t.wording), []).append(t.id.rsplit("/", 1)[1])
    for step, wordings in (("rule", 2), ("find", 2), ("closest", 2), ("decide", 2), ("missing", 1)):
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
    assert made["closest/in use/graphs-there"].do(says(closest="monitoring"))["right"]
    assert made["closest/in use/graphs-not-there"].do(says(closest=""))["right"]
    assert made["decide/in use/graphs-covers"].do(says(fits="have"))["right"]
    assert not made["decide/in use/graphs-another-job"].do(says(fits="have"))["right"]
    assert made["decide/in use/job-trends-widen"].do(says(fits="widen"))["right"]
    assert made["missing/in use/job-trends"].do(says(missing="A chart"))["right"] and not made["missing/in use/job-trends"].do(says(missing="More"))["right"]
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


def test_what_covers_an_idea_is_never_among_those_it_should_pick_none_of():
    for case in CASES:
        for step in ("closest", "decide"):
            for name, shown, _ in steps._questions(step, case, "", RULES):
                listed = shown[0] if step == "closest" else [shown[0]]
                hit = {e["id"] for e in listed} & {*case.want.get("target", []), *case.want.get("near", [])}
                assert bool(hit) is name.endswith(("-there", "-covers", "-widen")) & (not name.endswith("not-there")), name
                assert step == "decide" or len(listed) == steps.SHOWN


def test_a_whole_run_goes_on_with_the_best_wordings_and_the_held_back_half_has_no_say(tmp_path, monkeypatch, capsys):
    made = steps.tasks(CASES, ROOT / "prompts" / "study", RULES)
    right = {t.id: {"right": t.wording == "examples" and not t.held_back or t.held_back} for t in made}
    assert steps.best(made, right) == {"rule": "examples", "find": "in use", "closest": "examples", "decide": "examples", "missing": "in use"}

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


def test_as_is_goes_straight_to_the_whole_test(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(evals, "LocalModel", lambda *_, **__: Backend())
    monkeypatch.setattr(Backend, "weights", lambda _: "org/fake", raising=False)
    assert evals.main(["--cases", str(ROOT / "config"), "--prompts", str(ROOT / "prompts"), "--kept", str(tmp_path), "--as-is"]) == 0
    told = capsys.readouterr().out
    assert "250 tests" in told and "Going on with" not in told and "org/fake simple:" in told
