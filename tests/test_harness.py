"""The one harness: several rounds against one bar, three ways side by side (B267, B274)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from agent_platform.evals import harness, ops, readers

ROOT = Path(__file__).resolve().parent.parent


def result(case: str, failed: tuple = (), harness: tuple = ()) -> ops.Result:
    return ops.Result(case, "x", failed, "", 1.0, (), harness)


def sit(job, rounds=1, claude=None):
    return harness.sit(job, None, rounds, claude or harness.Claude(Path("none")), lambda line: None)


LOOP = harness.Loop("a test", "code", 1, "never")


def job(run, **more):
    return harness.Job("ops", ["a", "b"], run, LOOP, **more)


def test_one_bad_round_means_the_job_does_not_pass():
    turns = iter([result("a"), result("b"), result("a"), result("b", ("late",), ("late",))])
    mac = "the Mac"
    score = harness.sit(job(lambda case, backend: next(turns) if backend == mac else result(case), code_adds=True), mac, 2,
                        harness.Claude(Path("none")), lambda line: None)
    assert score.harness == (2, 1) and score.needed == 2 and not score.passes
    assert score.wrong == (("b", 1, "late"),)
    assert "not yet  ops: 2, 1 of 2" in harness.report("m", [score], 2)


def test_what_code_puts_right_counts_only_for_a_job_that_has_code_to_add():
    one = result("a", failed=("model wrong",), harness=())
    assert sit(harness.Job("ops", ["a"], lambda case, backend: one, LOOP, code_adds=True)).passes
    assert not sit(harness.Job("news", ["a"], lambda case, backend: one, LOOP)).passes


def test_the_bar_is_14_of_the_ops_agents_16():
    assert harness.Score("ops", 16, (), (14,), ()).needed == 14


def test_every_job_with_cases_is_in_the_harness():
    found = harness.jobs(ROOT / "config", ROOT / "prompts")
    assert [j.name for j in found] == ["ops", "crazy-dave", "news", "short-questions", "explainer-marks", "learning-comments", "model-research"]
    assert len(found[0].cases) == 16 and all(j.code and j.loop.trigger and j.loop.tries for j in found)


STATED = "loop: {trigger: a new filing, check: code, tries: 2, hands_over: nothing is bought}\n"


def cases(tmp_path, loop=STATED):
    path = tmp_path / "shares.yaml"
    path.write_text("""version: 1
system: Say rise or fall.
""" + loop + """cases:
  - {id: a, prompt: Profits doubled., check: equals, expected: rise}
  - {id: b, prompt: Sales slumped., check: equals, expected: fall}
  - {id: c, prompt: Orders are up., check: equals, expected: rise}
""")
    return harness.file_job("shares", path)


class Says:
    def __init__(self, *words):
        self.words = list(words)

    def chat(self, body):
        return {"choices": [{"message": {"content": self.words.pop(0)}}]}


def test_a_new_job_is_a_file_of_cases_and_is_scored_three_ways(tmp_path):
    made = cases(tmp_path)
    claude = harness.Claude(tmp_path / "claude.jsonl")
    score = harness.sit(made, Says("rise", "rise", ""), 1, claude, lambda line: None)
    assert score.harness == (1,) and score.local == harness.Tally(right=1, wrong=1, unsure=1)
    assert score.code == harness.Tally(right=2, wrong=1), "always the commonest answer, with no AI"
    assert score.claude == harness.Tally(not_asked=3), "no reply is not a wrong reply"
    told = harness.report("m", [score], 1)
    assert "not asked" in told and "hands over: nothing is bought" in told and "most tries: 2" in told and "2 of 3" in told and "1 of 2, sure of 67%" in told


@pytest.mark.parametrize("loop", ["", "loop: {trigger: x, check: y, hands_over: z}\n",
                                  "loop: {trigger: x, check: y, tries: 0, hands_over: z}\n",
                                  "loop: {trigger: x, check: '', tries: 1, hands_over: z}\n"])
def test_a_job_that_does_not_state_its_loop_is_refused(tmp_path, loop):
    with pytest.raises(ops.CaseError):
        cases(tmp_path, loop)


def test_claude_is_asked_without_the_answers_and_only_for_the_very_question(tmp_path):
    made, kept = cases(tmp_path), tmp_path / "claude.jsonl"
    claude = harness.Claude(kept)
    harness.tally(made, lambda case: made.run(case, claude))
    asked = list(claude.asked.values())
    assert [set(q) for q in asked] == [{"key", "system", "user"}] * 3, "never what is expected"
    kept.write_text("".join(json.dumps({"key": q["key"], "reply": "rise"}) + "\n" for q in asked))
    again = harness.Claude(kept)
    assert harness.tally(made, lambda case: made.run(case, again)) == harness.Tally(right=2, wrong=1)
    path = tmp_path / "shares.yaml"
    path.write_text(path.read_text().replace("Say rise or fall.", "Say up or down."))
    changed = harness.file_job("shares", path)
    assert harness.tally(changed, lambda case: changed.run(case, again)) == harness.Tally(not_asked=3)


def test_a_model_that_is_gone_stops_the_run_and_is_not_scored(tmp_path):
    class Gone:
        def chat(self, body):
            raise harness.ModelGone("HTTP 503")

    made = cases(tmp_path)
    with pytest.raises(harness.ModelGone):
        harness.sit(made, Gone(), 1, harness.Claude(tmp_path / "none"), lambda line: None)


def test_every_agent_case_can_be_put_to_claude_and_answered_with_no_ai():
    claude = harness.Claude(Path("none"))
    for made in harness.jobs(ROOT / "config", ROOT / "prompts"):
        first = made.cases[0]
        with pytest.raises(harness.NotAsked):
            made.run(first, claude)
        assert made.code(first).id == first.id
    assert claude.asked
    news = [c for c in readers.load(ROOT / "config" / "readers-eval.yaml") if c.job == "why"]
    assert all(readers.without_a_model(c).answer for c in news)


def test_the_agents_own_code_takes_an_answer_from_no_ai_and_from_claude(tmp_path):
    ops_job = harness.jobs(ROOT / "config", ROOT / "prompts")[0]
    quiet = next(c for c in ops_job.cases if c.id == "digest-quiet-day")
    assert ops_job.code(quiet).harness == (), "saying nothing is right on a quiet day"
    claude = harness.Claude(tmp_path / "claude.jsonl")
    with pytest.raises(harness.NotAsked):
        ops_job.run(quiet, claude)
    (key,) = claude.asked
    (tmp_path / "claude.jsonl").write_text(json.dumps({"key": key, "reply": harness.ALL_NORMAL}) + "\n")
    assert ops_job.run(quiet, harness.Claude(tmp_path / "claude.jsonl")).harness == ()


def test_a_plain_run_lets_no_model_reason_first(monkeypatch):
    limits = harness.context.load()
    limits = replace(limits, agents=limits.agents | {"ops": replace(limits.agents["ops"], thinking_tokens=2048)})
    monkeypatch.setattr(harness.context, "load", lambda path: limits)

    def asked(plain):
        job = harness.jobs(ROOT / "config", ROOT / "prompts", plain)[0]
        seen = []

        class Model(harness.Silent):
            def chat(self, body):
                seen.append(body["chat_template_kwargs"]["enable_thinking"])
                return super().chat(body)
        job.run(next(c for c in job.cases if c.id == "digest-two-urgent-alerts"), Model())
        return seen
    assert asked(False)[0] is True and set(asked(True)) == {False}


def test_a_good_answer_to_each_comment_case_passes_and_a_wrong_one_fails():
    """The first cases could not be passed by any answer, because a pattern had to match all of it."""
    job = next(j for j in harness.jobs(ROOT / "config", ROOT / "prompts") if j.name == "learning-comments")

    class Model:
        def __init__(self, related: list[str]) -> None:
            self.text = json.dumps({"related": related, "missed": [], "change": "Add a part."}, indent=2)

        def chat(self, body):
            return {"choices": [{"message": {"content": self.text}}]}

    for case in job.cases:
        assert job.run(case, Model([case.expected, "idea-gateway"])).failed == (), case.id
        others = [i["id"] for i in harness.offered(case)[0] if i["id"] != case.expected]
        assert job.run(case, Model(others[:4])).failed, case.id
        assert job.run(case, Model([*others[:4], case.expected])).failed, "the agent keeps only four"
    assert sum(not job.code(case).failed for case in job.cases) > 0


def test_the_explainer_cases_use_the_real_points_and_a_false_tick_is_counted_apart():
    job = next(j for j in harness.jobs(ROOT / "config", ROOT / "prompts") if j.name == "explainer-marks")
    assert {c.right for c in job.cases} == {"covered", "missed"} and len({c.id for c in job.cases}) == len(job.cases)

    class Model:
        def __init__(self, mark: str, quote: str) -> None:
            self.text = json.dumps({"quote": quote, "mark": mark})

        def chat(self, body):
            return {"choices": [{"message": {"content": self.text}}]}

    for case in job.cases:
        there = " ".join(case.words.split()[:6])
        ticked, missed = job.run(case, Model("covered", there)), job.run(case, Model("missed", ""))
        assert (not ticked.failed, not missed.failed) == ((True, False) if case.right == "covered" else (False, True)), case.id
        assert not job.run(case, Model("covered", "words nobody wrote here")).failed or case.right == "covered"
        assert ("1 times in 1" in job.apart([ticked])) == (case.right == "missed")
    assert 0 < sum(not job.code(case).failed for case in job.cases) < len(job.cases)


def test_the_research_cases_catch_a_claim_taken_for_a_result():
    """Through the model scout's own code (B424)."""
    job = next(j for j in harness.jobs(ROOT / "config", ROOT / "prompts") if j.name == "model-research")

    class Says:
        def __init__(self, words):
            self.words = [words] if isinstance(words, str) else list(words)

        def count_tokens(self, system, user):
            return (len(system) + len(user)) // 4

        def chat(self, body):
            return harness._reply(self.words.pop(0))

    for case in job.cases:
        assert job.run(case, Says(case.good)).failed == (), case.id
        assert job.run(case, Says(case.bad)).failed, case.id
        assert job.run(case, Says("It looks good.")).failed[0].startswith(harness.NO_ANSWER), case.id
    kinds = [c.expect["evidence"] for c in job.cases]
    assert kinds.count("claimed") >= 3 and "nothing" in kinds, "pages that claim without showing are the point"
    alone = [job.code(c) for c in job.cases]
    assert sum(not r.failed for r in alone) < len(alone) * harness.BAR, "plain code can't do this job"
    size = next(c for c in job.cases if c.id == "size-is-not-a-test")
    boast = job.run(size, Says(size.bad.replace("from 60 GB to 9.2 GB\"", "from 60 GB to 9.2 GB with a new\"")))
    assert boast.failed == (harness.FALSE_RESULT,) and job.apart([boast]).startswith("1 times in 1")
