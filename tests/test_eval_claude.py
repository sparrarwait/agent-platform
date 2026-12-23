"""Testing Claude's answers inside ops, only on a change and within its money (decision B174)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from agent_platform import context
from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.ops import __main__ as main
from agent_platform.agents.ops.jobs import Ops
from agent_platform.appliance import render
from agent_platform.evals import claude
from agent_platform.evals import ops as evals
from agent_platform.evals.replay import ModelGone

ROOT = Path(__file__).resolve().parent.parent
PROMPTS = ROOT / "prompts"
CASES = evals.load(ROOT / "config" / "ops-eval.yaml")
TRIAGE = [c for c in CASES if c.job == "triage"]
NOW = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)


class Gateway:
    """The real appliance's part. Anything that could act on the platform isn't here at all."""

    def __init__(self):
        self.journal, self.chats, self.firing, self.down = [], [], [], set()
        self.answer = json.dumps(TRIAGE[0].answers["good"])
        self.used, self.tokens = (2000, 300), 1000

    def alerts(self):
        return self.firing

    def events(self, kind, since, limit=50):
        found = [e for e in self.journal if e["kind"] == kind and datetime.fromisoformat(e["at"]) >= since]
        return found[-limit:], max(0, len(found) - limit)

    def record(self, kind, payload, timeout=30):
        if "journal" in self.down:
            raise ApplianceError("journal is down")
        self.journal.append({"kind": kind, "at": self.now.isoformat(), "payload": json.loads(json.dumps(payload))})

    def count_tokens(self, model, system, user):
        assert model == "claude-sonnet"
        return self.tokens

    def chat(self, body):
        self.chats.append(body)
        if "claude" in self.down:
            raise ApplianceError("HTTP 500", 500)
        return {"choices": [{"message": {"content": self.answer}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": self.used[0], "completion_tokens": self.used[1]}}

    def kinds(self, kind):
        return [e["payload"] for e in self.journal if e["kind"] == kind]


@pytest.fixture
def gateway():
    g = Gateway()
    g.now = NOW
    return g


def exam(gateway, cases=CASES, prompts=PROMPTS):
    agent = Ops(gateway, context.load(), 1.0, prompts, clock=lambda: gateway.now, log=lambda _: None)
    return claude.Exam(agent, cases, clock=lambda: gateway.now)


def ticks(e, n=20):
    for _ in range(n):
        e.tick()


def test_each_urgent_alert_case_is_asked_once_one_at_a_time(gateway):
    e = exam(gateway)
    e.tick()
    assert len(gateway.chats) == 1
    ticks(e)
    assert [p["case"] for p in gateway.kinds("ops.eval")] == [c.id for c in TRIAGE]
    ticks(exam(gateway))  # a restart with nothing changed
    assert len(gateway.chats) == len(TRIAGE)


def test_a_changed_case_prompt_or_model_is_asked_again(gateway, tmp_path, monkeypatch):
    ticks(exam(gateway))
    ticks(exam(gateway, [replace(TRIAGE[0], sha256="new"), *CASES[1:]]))
    assert len(gateway.chats) == len(TRIAGE) + 1
    before = claude.fingerprint(TRIAGE[0], PROMPTS)
    (tmp_path / "ops").mkdir()
    (tmp_path / "ops" / "triage.md").write_text("Be brief.")
    assert claude.fingerprint(TRIAGE[0], tmp_path) != before
    monkeypatch.setattr(claude, "CLAUDE_SONNET", "anthropic/next")
    assert claude.fingerprint(TRIAGE[0], PROMPTS) != before


def test_it_stops_at_25_cents_in_30_days_whatever_the_calls_cost(gateway):
    gateway.used = (8000, 4096)  # as dear as a call can be
    ticks(exam(gateway, [replace(TRIAGE[0], sha256=str(i)) for i in range(20)]))
    spent = sum(p["cost_usd"] for p in gateway.kinds("ops.model_call"))
    assert 0.1 < spent <= claude.MOST_USD
    asked = len(gateway.chats)
    gateway.now = NOW + timedelta(days=31)
    exam(gateway, [replace(TRIAGE[0], sha256="later")]).tick()
    assert len(gateway.chats) == asked + 1


def test_a_case_too_long_to_price_is_not_asked(gateway):
    gateway.tokens = claude.MOST_TOKENS + 1
    exam(gateway).tick()
    [result] = gateway.kinds("ops.eval")
    assert not gateway.chats and "over 8000" in result["failed"][0]


def test_its_spend_counts_towards_ops_own_dollar(gateway):
    gateway.record("ops.model_call", {"task": "triage", "cost_usd": 0.97})
    ticks(exam(gateway))
    assert not gateway.chats
    gateway.journal.clear()
    e = exam(gateway)
    e.tick()
    [call] = gateway.kinds("ops.model_call")
    assert call["task"] == claude.TASK and e.agent.models().spent(NOW) == pytest.approx(call["cost_usd"]) and call["cost_usd"] > 0


def test_a_real_urgent_alert_comes_first(gateway):
    gateway.firing = [{"labels": {"tier": "urgent"}}]
    e = exam(gateway)
    ticks(e)
    assert not gateway.chats
    gateway.firing = [{"labels": {"tier": "digest"}}]
    e.tick()
    assert len(gateway.chats) == 1


@pytest.mark.parametrize("down", ["claude", "journal"])
def test_a_failure_waits_a_day_and_the_money_still_counts(gateway, down):
    gateway.down.add(down)
    e = exam(gateway)
    with pytest.raises((ModelGone, ApplianceError)):
        e.tick()
    ticks(e)
    assert len(gateway.chats) == 1 and sum(e.agent.unrecorded_usd) > 0
    gateway.down.clear()
    gateway.now = NOW + claude.PAUSE
    e.tick()
    assert len(gateway.chats) == 2 and gateway.kinds("ops.eval")


def test_the_test_can_reach_nothing_but_claude(gateway):
    """A case where the right answer is the kill switch leaves the real one alone: Gateway has no
    such method, and the agent's code would crash if it looked for one."""
    case = next(c for c in TRIAGE if c.expect["engage"])
    gateway.answer = json.dumps(case.answers["good"])
    exam(gateway, [case]).tick()
    [result] = gateway.kinds("ops.eval")
    assert result["failed"] == []
    assert {e["kind"] for e in gateway.journal} == {"ops.model_call", "ops.eval"}
    assert {n for n in vars(claude.Claude(gateway)) if n != "asked"} == {"_count", "_chat"}


def test_the_score_is_the_newest_answer_to_each_case_as_it_is_now():
    a, b = TRIAGE[:2]
    past = [{"case_sha256": a.sha256, "failed": []}, {"case_sha256": a.sha256, "failed": ["x"]},
            {"case_sha256": b.sha256, "failed": ["x"]}, {"case_sha256": b.sha256, "failed": []},
            {"case_sha256": "an older case", "failed": ["x"]}]
    assert claude.score(CASES, past) == {
        "agent": "ops", "route": "claude-sonnet", "slipped": [a.id], "total": 2, "passed": 1}
    assert claude.score(CASES, []) is None
    names = [(g.name, g.labels["model"]) for g in evals.all_gauges(
        {"agent": "ops", "route": "local", "slipped": [], "total": 1, "passed": 1}, claude.score(CASES, past), NOW)]
    assert ("platform_agent_eval_last_run_timestamp_seconds", "claude-sonnet") not in names
    assert ("platform_agent_eval_passed", "claude-sonnet") in names and names == sorted(names, key=lambda n: n[0])


def test_the_agent_starts_without_its_test_cases(tmp_path):
    assert main.cases(tmp_path / "none.yaml") == []
    (tmp_path / "bad.yaml").write_text("version: 9")
    assert main.cases(tmp_path / "bad.yaml") == []
    tasks = yaml.safe_load((ROOT / "mac" / "ansible" / "roles" / "agents" / "tasks" / "main.yml").read_text())
    copied = next(t for t in tasks if t["name"].startswith("Copy the agents' code"))["loop"]
    assert {"src": "config/ops-eval.yaml", "dest": "runtime/config/"} in copied


def test_the_model_named_is_the_one_the_gateway_uses():
    from agent_platform.identity.registry import load

    [sonnet] = [m for m in render.litellm_config(load())["model_list"] if m["model_name"] == "claude-sonnet"]
    assert sonnet["litellm_params"]["model"] == render.CLAUDE_SONNET
