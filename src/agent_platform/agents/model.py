"""Every model call an agent makes goes through here (decisions B50, B113, B114, B116 to B119).

Before a call: the prompt is built in one fixed order from dated blocks, its tokens are counted
with the model's own tokenizer, and it is checked against the agent's context budget, its turn
cap and, for Claude, its monthly money. A call that breaks any of them is not sent; nothing is
cut to fit. After a call: tokens, budget fill, cache reads, cost and the prompt's hash go in the
journal as `<agent>.model_call`. Each run starts with nothing but its own blocks.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

from agent_platform import context
from agent_platform.agents import trail
from agent_platform.agents.appliance import Appliance, ApplianceError, record_patiently
from agent_platform.appliance.render import CLAUDE_HAIKU_PRICES, CLAUDE_SONNET_PRICES

PRICES = {"claude-sonnet": CLAUDE_SONNET_PRICES, "claude-haiku": CLAUDE_HAIKU_PRICES}
SPEND_WINDOW = timedelta(days=30)  # the same window as LiteLLM's own cap (B50)
MAX_CALL_EVENTS = 200
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
SPARE_TOKENS = 64  # left unused in the local window when the model thinks, as a margin


class ModelRefused(Exception):
    """The call wasn't made, or its answer can't be used. The run carries on without it."""


@dataclass(frozen=True)
class Block:
    """Something put in a prompt. It always says where it came from and when it was true (B117)."""

    source: str
    as_of: datetime
    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.as_of, datetime) or self.as_of.tzinfo is None:
            raise ValueError(f"{self.source}: a block needs a date with a time zone")

    def render(self) -> str:
        return f"## {self.source} (as of {self.as_of:%Y-%m-%d %H:%M %Z})\n{self.text}"


def build_prompt(now: datetime, blocks: Sequence[Block], question: str) -> str:
    """The run date, then the data, then the question last (B119). Instructions go in the system prompt."""
    return "\n\n".join([f"It is {now:%A %Y-%m-%d %H:%M %Z}.", *(b.render() for b in blocks), question])


@dataclass
class Models:
    """The models one agent may use, for one run. Make a new one for each run: `turn` never resets."""

    agent: str
    appliance: Appliance
    limits: context.Limits
    claude_budget_usd: float
    prompts: Path
    unrecorded_usd: list[float] = field(default_factory=list)  # shared between runs by the caller
    turn: int = 0
    record_as: str = "model_call"  # `spent` adds up `model_call` events only

    @property
    def kind(self) -> str:
        """How the journal spells this agent's name: `platformd` accepts no other (B161)."""
        return self.agent.replace("-", "_")

    def spent(self, now: datetime) -> float:
        """This agent's own Claude spend. LiteLLM's cap covers all agents together (B50)."""
        calls, left_out = self.appliance.events(f"{self.kind}.model_call", now - SPEND_WINDOW, MAX_CALL_EVENTS)
        if left_out:
            # Too many calls to add up here is far more than this agent should ever make.
            raise ModelRefused(f"{left_out + len(calls)} model calls in 30 days: spend can't be checked")
        return sum(float(c["payload"].get("cost_usd", 0)) for c in calls) + sum(self.unrecorded_usd)

    def ask(self, model: str, task: str, blocks: Sequence[Block], question: str, now: datetime) -> str:
        self.turn += 1
        route = "local" if model == "local" else "claude"
        system = (self.prompts / self.agent / f"{task}.md").read_text()
        user = build_prompt(now, blocks, question)
        reserve = self.limits.output_reserve_tokens[route]
        try:
            # Turn cap and permission first: a refused call shouldn't even count tokens.
            context.check_call(self.limits, self.agent, route, 0, self.turn)
            for block in blocks:
                context.check_tool_result(self.limits, self.agent,
                                          self.appliance.count_tokens(model, "-", block.render()))
            tokens = self.appliance.count_tokens(model, system, user)
            context.check_call(self.limits, self.agent, route, tokens, self.turn)
            if route == "claude":
                self._check_money(model, tokens, reserve, now)
            thinking = self.limits.agents[self.agent].thinking_tokens if route == "local" else 0
            if thinking:  # the reasoning comes out of the same answer, so it needs room of its own
                reserve = max(reserve, min(reserve + thinking, self.limits.windows[route] - SPARE_TOKENS - tokens))
            began = time.monotonic()
            answer = self.appliance.chat(self._body(model, route, system, user, reserve, thinking > 0))
        except context.ContextBudgetError as exc:
            trail.add(f"{route} {task}", wrong="over its limits")
            raise ModelRefused(str(exc)) from exc
        except ModelRefused:  # the money check: there isn't enough left, or the spend can't be read
            trail.add(f"{route} {task}", wrong="not sent")
            raise
        except ApplianceError as exc:
            trail.add(f"{route} {task}", wrong=trail.why(exc))
            raise ModelRefused(f"{model}: {exc}") from exc
        try:
            return self._finish(model, route, task, system, user, tokens, answer, time.monotonic() - began)
        except ModelRefused:
            if not (thinking and self._cut_off(answer) and self.turn < self.limits.agents[self.agent].max_turns):
                raise
        # It reasoned until the room ran out and never answered. Ask once more without the reasoning (B264).
        self.turn += 1
        try:
            began = time.monotonic()
            answer = self.appliance.chat(self._body(
                model, route, system, user, self.limits.output_reserve_tokens[route], False))
        except ApplianceError as exc:
            trail.add(f"{route} {task}", wrong=trail.why(exc))
            raise ModelRefused(f"{model}: {exc}") from exc
        return self._finish(model, route, task, system, user, tokens, answer, time.monotonic() - began)

    def send(self, task: str, body: dict[str, Any]) -> dict[str, Any]:
        """A finished question for the local model, sent as it is and answered as it came (B269).

        For a job whose words are tested exactly as written. The same limits and the same record as
        `ask`, but the caller judges the answer. Raises ContextBudgetError or ApplianceError.
        """
        self.turn += 1
        system, user = (m["content"] for m in body["messages"])
        try:
            context.check_call(self.limits, self.agent, "local", 0, self.turn)
            tokens = self.appliance.count_tokens("local", system, user)
            context.check_call(self.limits, self.agent, "local", tokens, self.turn)
            began = time.monotonic()
            answer = self.appliance.chat({**body, "model": "local"})
        except context.ContextBudgetError:
            trail.add(f"local {task}", wrong="over its limits")
            raise
        except ApplianceError as exc:
            trail.add(f"local {task}", wrong=trail.why(exc))
            raise
        try:
            self._finish("local", "local", task, system, user, tokens, answer, time.monotonic() - began)
        except ModelRefused:
            pass  # recorded; an answer that was cut short is the caller's to refuse
        return answer

    @staticmethod
    def _cut_off(answer: dict[str, Any]) -> bool:
        try:
            return answer["choices"][0].get("finish_reason") == "length"
        except (KeyError, IndexError, TypeError, AttributeError):
            return False

    def _check_money(self, model: str, tokens: int, reserve: int, now: datetime) -> None:
        price = PRICES[model]
        worst = tokens * price["cache_creation_input_token_cost"] + reserve * price["output_cost_per_token"]
        spent = self.spent(now)
        if spent + worst > self.claude_budget_usd:
            raise ModelRefused(f"{self.agent} has spent ${spent:.2f} of its ${self.claude_budget_usd:.2f}, "
                               f"and this call could cost ${worst:.2f}")

    @staticmethod
    def _body(model: str, route: str, system: str, user: str, reserve: int, think: bool) -> dict[str, Any]:
        if route == "local":
            return {"model": model, "max_tokens": reserve, "temperature": 0,
                    "chat_template_kwargs": {"enable_thinking": think},
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        # No temperature or JSON mode: this Claude refuses the first, and LiteLLM builds the
        # second from a forced tool call, which it refuses too. The thinking it does counts
        # towards max_tokens, so effort is kept low.
        stable = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        return {"model": model, "max_tokens": reserve, "output_config": {"effort": "low"},
                "messages": [{"role": "system", "content": stable}, {"role": "user", "content": user}]}

    def _finish(self, model: str, route: str, task: str, system: str, user: str, tokens: int,
                answer: dict[str, Any], seconds: float) -> str:
        try:
            choice, usage = answer["choices"][0], answer["usage"]
            text = choice["message"]["content"] or ""
            tokens_in, tokens_out = int(usage["prompt_tokens"]), int(usage["completion_tokens"])
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            if route == "claude":  # it may well have been charged for
                self.unrecorded_usd.append(tokens * PRICES[model]["cache_creation_input_token_cost"]
                                           + self.limits.output_reserve_tokens[route]
                                           * PRICES[model]["output_cost_per_token"])
            trail.add(f"{route} {task}", seconds, "not usable")
            raise ModelRefused(f"{model} gave a strange answer") from exc
        cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        cost = 0.0
        if route == "claude":
            # As if nothing was cached and the prefix was written: never less than the bill.
            cost = (tokens_in * PRICES[model]["cache_creation_input_token_cost"]
                    + tokens_out * PRICES[model]["output_cost_per_token"])
        budget = self.limits.agents[self.agent].input_tokens[route]
        try:
            # A run of many local calls waits for a busy journal. A `model_call` doesn't: `ops` may be
            # on its way to the kill switch, and a second copy would count as spend twice.
            record = self.appliance.record if self.record_as == "model_call" else partial(record_patiently, self.appliance)
            record(f"{self.kind}.{self.record_as}", {
                "model": model, "task": task, "turn": self.turn, "run": trail.run_id(), "seconds": round(seconds, 1), "tokens_counted": tokens, "tokens_in": tokens_in,
                "tokens_out": tokens_out, "tokens_cached": cached, "budget_fill": round(tokens / budget, 3),
                "cost_usd": round(cost, 6), "finish": str(choice.get("finish_reason")),
                "system_sha256": hashlib.sha256(system.encode()).hexdigest(),
                "prompt_sha256": hashlib.sha256(user.encode()).hexdigest(),
            })
        except ApplianceError:
            self.unrecorded_usd.append(cost)
            raise
        if choice.get("finish_reason") != "stop":
            trail.add(f"{route} {task}", wrong="cut short")
            raise ModelRefused(f"{model} stopped early: {choice.get('finish_reason')}")
        if route == "local":  # the opening tag is often part of the prompt, so only the closing one comes back
            text = text.rsplit("</think>", 1)[-1]
        text = _THINK.sub("", text).strip()
        if not text:
            trail.add(f"{route} {task}", wrong="said nothing")
            raise ModelRefused(f"{model} said nothing")
        return text
