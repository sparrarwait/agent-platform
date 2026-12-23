"""Test Claude on the ops agent's urgent alerts, only when something changed (decision B174).

Only an agent's certificate reaches Claude (B49), so this half of the test runs inside `ops`,
between its own rounds. It gets no way to act: the case runs on a frozen day (replay.py), and
this module passes on two things only, counting tokens and asking Claude.

A case is due when its text, the triage prompt or the Claude model has changed since it was last
asked. Real alerts come first, one case is asked at a time, and it stops at $0.25 in 30 days.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model import PRICES, SPEND_WINDOW
from agent_platform.agents.ops.jobs import TRIAGE_MODEL, Ops
from agent_platform.appliance.render import CLAUDE_SONNET
from agent_platform.evals import ops as evals
from agent_platform.evals.replay import ModelGone

KIND = "ops.eval"
CALL = "ops.model_call"  # so that ops's own $1 limit counts these too
TASK = "eval_triage"
MOST_USD = 0.25  # in 30 days
MOST_TOKENS = 8_000  # in one case, so that the dearest possible call is known beforehand
PAUSE = timedelta(days=1)  # after Claude couldn't be asked


def fingerprint(case: evals.Case, prompts: Path) -> str:
    """Changes when a new answer could differ for a reason we control."""
    prompt = (prompts / "ops" / "triage.md").read_bytes()
    return hashlib.sha256(b"\0".join([case.sha256.encode(), prompt, CLAUDE_SONNET.encode()])).hexdigest()


class Claude:
    """Claude through the gateway, and nothing else the agent can reach."""

    def __init__(self, appliance: Appliance) -> None:
        self._count, self._chat = appliance.count_tokens, appliance.chat
        self.asked = False

    def count_tokens(self, system: str, user: str) -> int:
        try:
            tokens = self._count(TRIAGE_MODEL, system, user)
        except ApplianceError as exc:
            raise ModelGone(str(exc)) from exc
        if tokens > MOST_TOKENS:
            raise ApplianceError(f"the case is {tokens} tokens, over {MOST_TOKENS}")
        return tokens

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        self.asked = True
        try:
            return self._chat(body)
        except ApplianceError as exc:
            raise ModelGone(str(exc)) from exc


@dataclass
class Exam:
    agent: Ops
    cases: list[evals.Case]
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    due: list[evals.Case] | None = None  # None until the journal has been read
    not_before: datetime | None = None
    unrecorded: list[float] = field(default_factory=list)  # asked, and never written down

    def tick(self) -> None:
        """At most one case. Called once a minute, after the agent has seen to any alerts."""
        now = self.clock()
        if self.due == [] or (self.not_before and now < self.not_before):
            return
        if any(a["labels"].get("tier") == "urgent" for a in self.agent.appliance.alerts()):
            return
        self.not_before = now + PAUSE  # unless this one works: never a loop of failures
        if self.due is None:
            past, _ = self.agent.appliance.events(KIND, now - timedelta(days=3650), 200)
            asked = {e["payload"].get("fingerprint") for e in past}
            self.due = [c for c in self.cases
                        if c.job == "triage" and fingerprint(c, self.agent.prompts) not in asked]
        if self.due and self._can_afford(now):
            self._ask(self.due[0], now)
            self.due.pop(0)
            self.not_before = None

    def _worst(self) -> float:
        limits, price = self.agent.limits, PRICES[TRIAGE_MODEL]
        return (MOST_TOKENS * price["cache_creation_input_token_cost"]
                + limits.output_reserve_tokens["claude"] * price["output_cost_per_token"])

    def _can_afford(self, now: datetime) -> bool:
        calls, left_out = self.agent.appliance.events(CALL, now - SPEND_WINDOW, 200)
        spent = sum(self.unrecorded) + sum(float(c["payload"].get("cost_usd", 0)) for c in calls
                                           if c["payload"].get("task") == TASK)
        everything = sum(self.agent.unrecorded_usd) + sum(float(c["payload"].get("cost_usd", 0)) for c in calls)
        worst = self._worst()
        return not left_out and spent + worst <= MOST_USD and everything + worst <= self.agent.claude_budget_usd

    def _ask(self, case: evals.Case, now: datetime) -> None:
        claude, cost = Claude(self.agent.appliance), self._worst()
        settled = False
        try:
            result, calls = evals.run_with_calls(case, TRIAGE_MODEL, claude, self.agent.limits,
                                                 self.agent.claude_budget_usd, self.agent.prompts)
            for call in calls:
                self.agent.appliance.record(CALL, {**call, "task": TASK})
            settled = bool(calls)
        finally:
            if claude.asked and not settled:  # it may well have been charged for
                self.unrecorded.append(cost)
                self.agent.unrecorded_usd.append(cost)
        self.agent.appliance.record(KIND, {
            "case": case.id, "case_sha256": case.sha256, "fingerprint": fingerprint(case, self.agent.prompts),
            "route": TRIAGE_MODEL, "model": CLAUDE_SONNET, "failed": list(result.failed), "answer": result.answer,
            "seconds": result.seconds})
        self.agent.log(f"tested Claude on {case.id}")


def score(cases: Iterable[evals.Case], past: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """Claude's newest result for each case as it is now, in the shape of a nightly run."""
    history: dict[str, list[dict[str, Any]]] = {}
    for p in past:
        history.setdefault(p["case_sha256"], []).append(p)
    latest = {c.id: history[c.sha256] for c in cases if c.job == "triage" and c.sha256 in history}
    if not latest:
        return None
    # Asked once per change, so one wrong answer after a right one is already worth a look.
    slips = [cid for cid, results in latest.items()
             if len(results) > 1 and results[-1]["failed"] and not results[-2]["failed"]]
    return {"agent": "ops", "route": TRIAGE_MODEL, "slipped": slips, "total": len(latest),
            "passed": sum(not results[-1]["failed"] for results in latest.values())}
