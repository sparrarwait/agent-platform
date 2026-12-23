"""Context budgets (B113, B114, B116, B117): every agent has one, and breaking it fails closed."""

from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path

import pytest
import yaml

from agent_platform import context
from agent_platform.context import (
    ContextBudgetError,
    check_call,
    check_tool_result,
    is_fresh,
)
from agent_platform.identity import registry

ROOT = Path(__file__).resolve().parent.parent
RAW = yaml.safe_load((ROOT / "config" / "context.yaml").read_text())
LIMITS = context.load()


def test_every_registered_agent_has_a_context_budget():
    agents = set(registry.load(ROOT / "config" / "agents.yaml").agents)
    assert agents == set(LIMITS.agents), "config/context.yaml must list exactly the agents in config/agents.yaml"


def test_local_budget_fits_the_served_window():
    """B53 serves an 8k context; every budget plus the answer reserve must fit inside it."""
    assert LIMITS.windows["local"] == 8192
    for name, agent in LIMITS.agents.items():
        assert agent.input_tokens["local"] + LIMITS.output_reserve_tokens["local"] <= 8192, name


def test_a_budget_over_the_window_is_refused():
    bad = copy.deepcopy(RAW)
    bad["agents"]["news"]["input_tokens"]["local"] = 8000
    with pytest.raises(ContextBudgetError, match="window"):
        context.parse(bad)


def test_config_mistakes_fail_closed():
    for mutate in (
        lambda d: d.pop("windows"),
        lambda d: d["agents"]["news"].pop("max_turns"),
        lambda d: d["agents"]["news"].__setitem__("max_turns", 0),
        lambda d: d["agents"]["news"]["input_tokens"].pop("claude"),
        lambda d: d["agents"]["newsletter"].__setitem__("max_tool_result_tokens", 5000),
    ):
        bad = copy.deepcopy(RAW)
        mutate(bad)
        with pytest.raises(ContextBudgetError):
            context.parse(bad)


def test_over_budget_call_is_refused_not_truncated():
    check_call(LIMITS, "news", "local", prompt_tokens=6000, turn=1)
    with pytest.raises(ContextBudgetError, match="over its"):
        check_call(LIMITS, "news", "local", prompt_tokens=6001, turn=1)


def test_an_agent_without_a_budget_or_route_cannot_call_a_model():
    with pytest.raises(ContextBudgetError, match="no context budget"):
        check_call(LIMITS, "stranger", "local", prompt_tokens=10, turn=1)
    with pytest.raises(ContextBudgetError, match="may not use"):
        check_call(LIMITS, "research", "claude", prompt_tokens=10, turn=1)


def test_tool_loops_have_a_turn_cap():
    cap = LIMITS.agents["news"].max_turns
    check_call(LIMITS, "news", "local", prompt_tokens=100, turn=cap)
    with pytest.raises(ContextBudgetError, match="past its cap"):
        check_call(LIMITS, "news", "local", prompt_tokens=100, turn=cap + 1)


def test_tool_results_are_bounded():
    cap = LIMITS.agents["news"].max_tool_result_tokens
    check_tool_result(LIMITS, "news", cap)
    with pytest.raises(ContextBudgetError, match="tool result"):
        check_tool_result(LIMITS, "news", cap + 1)


def test_stale_and_undated_items_are_left_out():
    today = dt.date(2026, 12, 13)
    limit = LIMITS.max_age_days["news_claim"]
    assert is_fresh(LIMITS, "news_claim", today - dt.timedelta(days=limit), today)
    assert not is_fresh(LIMITS, "news_claim", today - dt.timedelta(days=limit + 1), today)
    assert not is_fresh(LIMITS, "news_claim", None, today)
    assert not is_fresh(LIMITS, "news_claim", today + dt.timedelta(days=1), today)
    with pytest.raises(ContextBudgetError):
        is_fresh(LIMITS, "rumour", today, today)


def test_claude_context_matches_the_claude_spend_budget():
    """An agent with no Claude money (B47) gets no Claude context either, so the two can't drift apart."""
    agents = registry.load(ROOT / "config" / "agents.yaml").agents
    for name, agent in agents.items():
        if agent.claude_budget_usd_month == 0:
            assert LIMITS.agents[name].input_tokens["claude"] == 0, name
        else:
            assert LIMITS.agents[name].input_tokens["claude"] > 0, name
