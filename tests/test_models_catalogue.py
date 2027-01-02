"""The model registry, and the principle about who does what (B215 and B216)."""

from __future__ import annotations

import dataclasses

import pytest
import yaml
from test_mac_ansible import VARS

from agent_platform.appliance import render
from agent_platform.evals import ops, readers
from agent_platform.identity import registry
from agent_platform.models import catalogue

HELD = catalogue.load()
REG = registry.load()


def _with(**budgets):
    agents = {n: dataclasses.replace(a, claude_budget_usd_month=budgets.get(n, a.claude_budget_usd_month))
              for n, a in REG.agents.items()}
    return dataclasses.replace(REG, agents=agents)


def test_every_agent_with_claude_money_names_the_judgement_it_pays_for():
    catalogue.check_agents(HELD, REG)
    with pytest.raises(catalogue.CatalogueError, match="research has a Claude budget"):
        catalogue.check_agents(HELD, _with(research=1.0))
    with pytest.raises(catalogue.CatalogueError, match="no budget"):
        catalogue.check_agents(HELD, _with(ops=0.0))
    gone = dataclasses.replace(REG, agents={n: a for n, a in REG.agents.items() if n != "crazy-dave"})
    with pytest.raises(catalogue.CatalogueError, match="don't exist"):
        catalogue.check_agents(HELD, gone)


def test_whether_an_agent_keeps_to_the_principle_is_worked_out():
    def job(by, test):
        return {"agent": "ops", "job": "Look", "by": by, "judgement": "Why." if by == "claude" else None, "test": test}

    def standing(*jobs):
        return catalogue.standing(dataclasses.replace(HELD, jobs=list(jobs)), REG.agents["ops"])[0]

    assert standing() == catalogue.NO_MODEL
    assert standing(job("claude", "ops-days"), job("local", None)) == catalogue.MEETS
    assert standing(job("claude", None), job("local", "ops-days")) == catalogue.NOT_YET


def test_the_live_agents_as_they_stand():
    """Changes when a job gains a test or moves, which is the point."""
    now = {a.name: catalogue.standing(HELD, a)[0] for a in REG.agents.values() if a.live}
    assert now == {"ops": catalogue.MEETS, "crazy-dave": catalogue.MEETS, "news": catalogue.MEETS,
                   "model-scout": catalogue.MEETS, "analyst": catalogue.MEETS,
                   "architecture-scout": catalogue.NOT_YET,  # nothing tests its suggestions yet
                   "chaos": catalogue.NO_MODEL, "execution": catalogue.NO_MODEL,
                   "mailgate": catalogue.NO_MODEL}


def test_the_registry_names_the_models_that_are_really_running():
    by_weights = {m["weights"]: m for m in HELD.models if m["weights"]}
    served = VARS["local_model_variants"][VARS["local_model_variant"]]["weights"]
    in_use = {w for w, m in by_weights.items() if m["status"] == "in use"}
    assert in_use == {served, render.CLAUDE_SONNET}
    behind_the_gateway = {m["litellm_params"]["model"] for m in render.litellm_config(REG)["model_list"]} - {"hosted_vllm/local"}
    ready = {w for w, m in by_weights.items() if m["runs"] == "claude" and m["status"] in ("in use", "set up")}
    assert ready == behind_the_gateway
    assert {v["weights"] for v in VARS["local_model_variants"].values()} <= set(by_weights)


def test_jobs_with_the_ops_test_are_jobs_it_covers():
    covered = {c.job for c in ops.load(registry.DEFAULT_PATH.parent / "ops-eval.yaml")}
    assert covered == {"triage", "digest", "drift"}
    assert sum(j["test"] == "ops-days" for j in HELD.jobs) == len(covered)


def test_the_agents_that_read_the_web_have_a_test_for_each_of_their_jobs():
    covered = {(c.agent, c.job) for c in readers.load(registry.DEFAULT_PATH.parent / "readers-eval.yaml")}
    assert covered == {(agent, job) for agent, jobs in readers.JOBS.items() for job in jobs}
    assert {j["test"] for j in HELD.jobs if j["agent"] in readers.JOBS} == {"news-days", "crazy-dave-days"}


def test_tests_that_name_a_decision_name_a_real_one():
    log = (registry.DEFAULT_PATH.parents[1] / "DECISIONS.md").read_text()
    assert all(f"| {t['decision']} |" in log for t in HELD.tests if t["decision"])


@pytest.mark.parametrize("change", [
    lambda d: d["models"][0].update(status="best"),
    lambda d: d["models"][0].update(weights=None),
    lambda d: d["models"][0].update(source="http://example.org"),
    lambda d: d["models"][0].update(score=10),
    lambda d: d["models"].append(d["models"][0]),
    lambda d: d["tests"][0].update(use="maybe"),
    lambda d: d["tests"][0].update(gap=""),
    lambda d: d["jobs"][0].update(judgement=None),
    lambda d: d["jobs"][1].update(judgement="Something."),
    lambda d: d["jobs"][0].update(test="gone"),
    lambda d: d.pop("tests"),
    lambda d: d["approaches"][0].update(status="maybe"),
    lambda d: d["approaches"][0].update(source=None),
    lambda d: d.pop("machines"),
    lambda d: d["machines"][0].update(opens=""),
    lambda d: d["machines"][0].update(checked="soon"),
    lambda d: d["lists"][0].update(list="best"),
    lambda d: d["lists"].append(d["lists"][0]),
])
def test_a_mistake_in_the_registry_is_refused(tmp_path, change):
    data = yaml.safe_load(catalogue.DEFAULT_PATH.read_text())
    change(data)
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(catalogue.CatalogueError):
        catalogue.load(path)
