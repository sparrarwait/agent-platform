"""The shared harness test: several rounds against one bar (decision B267)."""

from __future__ import annotations

from pathlib import Path

from agent_platform.evals import ops, series
from agent_platform.evals.replay import LocalModel

ROOT = Path(__file__).resolve().parent.parent


def result(case: str, failed: tuple = (), harness: tuple = ()) -> ops.Result:
    return ops.Result(case, "x", failed, "", 1.0, (), harness)


def test_one_bad_round_means_the_job_does_not_pass():
    turns = iter([result("a"), result("b"), result("a"), result("b", ("late",), ("late",))])
    score = series.sit(series.Job("ops", ["a", "b"], lambda case: next(turns), code_adds=True), 2, lambda line: None)
    assert score.harness == (2, 1) and score.needed == 2 and not score.passes
    assert score.wrong == (("b", 1, "late"),)
    assert "not yet  ops: 2, 1 of 2" in series.report("m", [score], 2)


def test_what_code_puts_right_counts_only_for_a_job_that_has_code_to_add():
    one = result("a", failed=("model wrong",), harness=())
    assert series.sit(series.Job("ops", ["a"], lambda case: one, code_adds=True), 1, lambda _: None).passes
    assert not series.sit(series.Job("news", ["a"], lambda case: one), 1, lambda _: None).passes


def test_the_bar_is_14_of_the_ops_agents_16():
    assert series.Score("ops", 16, (), (14,), ()).needed == 14


def test_every_job_with_cases_is_in_the_harness():
    found = series.jobs(ROOT / "config", ROOT / "prompts", LocalModel())
    assert found[0].name == "ops" and {"analyse", "news", "crazy-dave"} <= {j.name for j in found}
    assert len(found[0].cases) == 16
