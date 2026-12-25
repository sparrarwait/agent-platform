"""Context budgets for model calls (decisions B113, B114, B116 and B117).

Models get less reliable as their input grows, long before the window is full. Every call
an agent makes therefore has a token budget from config/context.yaml, checked here before
the call is sent. Going over raises ContextBudgetError: the caller skips the agent for that
run and journals why. Nothing is truncated to make it fit, because cutting text drops the
instructions or the evidence without anyone knowing.

    limits = load()
    check_call(limits, "news", "local", prompt_tokens=5200, turn=1)
    bounded = check_tool_result(limits, "news", result_tokens=900)
    fresh = [i for i in items if is_fresh(limits, "news_claim", i.as_of, today)]

Token counts come from the model's own tokenizer (Claude's count_tokens endpoint, or the
local model's tokenizer), never from a guess based on characters.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parents[2] / "config" / "context.yaml"
MODELS = ("local", "claude")


class ContextBudgetError(ValueError):
    """A call, tool result or config that breaks a context budget. Fail closed: don't send it."""


@dataclass(frozen=True)
class AgentLimits:
    input_tokens: dict[str, int]
    max_turns: int
    max_tool_result_tokens: int
    # Room on top of the answer for the local model to reason first (B261). 0: it answers straight off.
    thinking_tokens: int = 0


@dataclass(frozen=True)
class Limits:
    windows: dict[str, int]
    output_reserve_tokens: dict[str, int]
    max_age_days: dict[str, int]
    agents: dict[str, AgentLimits]


def _positive_int(value: object, what: str, allow_zero: bool = False) -> int:
    low = 0 if allow_zero else 1
    if not isinstance(value, int) or isinstance(value, bool) or value < low:
        raise ContextBudgetError(f"{what} must be a whole number of at least {low}")
    return value


def _per_model(data: object, what: str, allow_zero: bool = False) -> dict[str, int]:
    if not isinstance(data, dict) or set(data) != set(MODELS):
        raise ContextBudgetError(f"{what} must name exactly {list(MODELS)}")
    return {m: _positive_int(data[m], f"{what}.{m}", allow_zero) for m in MODELS}


def parse(data: object) -> Limits:
    keys = {"version", "windows", "output_reserve_tokens", "max_age_days", "agents"}
    if not isinstance(data, dict) or set(data) != keys:
        raise ContextBudgetError(f"expected exactly {sorted(keys)}")
    if data["version"] != 1:
        raise ContextBudgetError("unknown version")
    windows = _per_model(data["windows"], "windows")
    reserve = _per_model(data["output_reserve_tokens"], "output_reserve_tokens")
    ages = data["max_age_days"]
    if not isinstance(ages, dict) or not ages:
        raise ContextBudgetError("max_age_days must name at least one kind of item")
    max_age = {str(k): _positive_int(v, f"max_age_days.{k}") for k, v in ages.items()}

    if not isinstance(data["agents"], dict) or not data["agents"]:
        raise ContextBudgetError("agents must map each agent to its limits")
    agents: dict[str, AgentLimits] = {}
    for name, entry in data["agents"].items():
        if not isinstance(entry, dict) or set(entry) - {"thinking_tokens"} != {"input_tokens", "max_turns", "max_tool_result_tokens"}:
            raise ContextBudgetError(f"{name}: expected input_tokens, max_turns, max_tool_result_tokens, "
                                     "and may have thinking_tokens")
        budgets = _per_model(entry["input_tokens"], f"{name}.input_tokens", allow_zero=True)
        for model, budget in budgets.items():
            if budget + reserve[model] > windows[model]:
                raise ContextBudgetError(
                    f"{name}: {model} budget {budget} plus the {reserve[model]} answer reserve "
                    f"is over the {windows[model]}-token window"
                )
        turns = _positive_int(entry["max_turns"], f"{name}.max_turns")
        tool = _positive_int(entry["max_tool_result_tokens"], f"{name}.max_tool_result_tokens")
        largest = max(budgets.values())
        if largest and tool > largest // 2:
            raise ContextBudgetError(f"{name}: one tool result may use at most half the input budget")
        thinking = _positive_int(entry.get("thinking_tokens", 0), f"{name}.thinking_tokens", allow_zero=True)
        agents[str(name)] = AgentLimits(budgets, turns, tool, thinking)
    return Limits(windows, reserve, max_age, agents)


def load(path: Path = CONFIG) -> Limits:
    return parse(yaml.safe_load(path.read_text()))


def _agent(limits: Limits, agent: str) -> AgentLimits:
    found = limits.agents.get(agent)
    if found is None:
        raise ContextBudgetError(f"{agent} has no context budget, so it may not call a model")
    return found


def check_call(limits: Limits, agent: str, model: str, prompt_tokens: int, turn: int) -> None:
    """Raise unless this call fits the agent's budget for that model and its turn cap."""
    if model not in MODELS:
        raise ContextBudgetError(f"unknown model route {model!r}")
    own = _agent(limits, agent)
    budget = own.input_tokens[model]
    if budget == 0:
        raise ContextBudgetError(f"{agent} may not use {model}")
    if prompt_tokens > budget:
        raise ContextBudgetError(f"{agent}: {prompt_tokens} tokens is over its {budget}-token {model} budget")
    if turn > own.max_turns:
        raise ContextBudgetError(f"{agent}: turn {turn} is past its cap of {own.max_turns}; end the run")


def check_tool_result(limits: Limits, agent: str, result_tokens: int) -> None:
    """Raise if a tool result is bigger than the agent may be given (the tool must page instead)."""
    cap = _agent(limits, agent).max_tool_result_tokens
    if result_tokens > cap:
        raise ContextBudgetError(f"{agent}: a {result_tokens}-token tool result is over its {cap}-token cap")


def is_fresh(limits: Limits, kind: str, as_of: dt.date | None, today: dt.date) -> bool:
    """True if an item of this kind is recent enough to go in a prompt. Undated items never are."""
    if kind not in limits.max_age_days:
        raise ContextBudgetError(f"no maximum age set for {kind!r}")
    if as_of is None or as_of > today:
        return False
    return (today - as_of).days <= limits.max_age_days[kind]
