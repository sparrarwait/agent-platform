"""Check each agent's threat card before it can go live (decision B155).

The cards are in config/agent-threats.yaml and docs/threat-model.md explains them. This module
only finds mistakes; tests/test_threats.py runs it on every pull request.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import yaml

from agent_platform.identity.registry import Agent, Registry

ROOT = Path(__file__).resolve().parents[2]
CARDS = ROOT / "config" / "agent-threats.yaml"
AGENTS_COMPOSE = ROOT / "mac" / "agents" / "compose.yaml"
RISKS = tuple(f"ASI{n:02}" for n in range(1, 11))
FIELDS = {"reviewed", "access", "untrusted_input", "worst_case", "risks", "before_live"}
ANSWERS = ({"defence", "tests"}, {"defence", "tests", "accepted"}, {"not_applicable"})


def access(agent: Agent) -> dict[str, Any]:
    return {
        "egress": sorted(agent.egress),
        "services": sorted(agent.services),
        "claude_budget_usd_month": agent.claude_budget_usd_month,
        "broker": agent.broker,
    }


def starting_containers(compose: dict[str, Any]) -> set[str]:
    """Agents the next playbook run would start. A service behind a compose profile stays off."""
    return {name for name, service in (compose.get("services") or {}).items() if not (service or {}).get("profiles")}


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _card_problems(name: str, card: Any, agent: Agent, starts: bool, tests: set[str]) -> list[str]:
    if not isinstance(card, dict) or set(card) != FIELDS:
        return [f"{name}: a card has exactly {sorted(FIELDS)}"]
    problems = []
    if not isinstance(card["reviewed"], dt.date):
        problems.append(f"{name}: `reviewed` must be a date")
    for field in ("untrusted_input", "worst_case"):
        if not _text(card[field]):
            problems.append(f"{name}: `{field}` is empty")

    declared = card["access"] if isinstance(card["access"], dict) else {}
    declared = {k: sorted(v) if isinstance(v, list) else v for k, v in declared.items()}
    if declared != access(agent):
        problems.append(f"{name}: its access in config/agents.yaml has changed. Go through the card's risks "
                        f"again, then set `access` to {access(agent)}")

    risks = card["risks"] if isinstance(card["risks"], dict) else {}
    for risk in sorted(set(RISKS) ^ set(risks)):
        problems.append(f"{name}: {risk} is {'not one of the ten risks' if risk in risks else 'unanswered'}")
    for risk in (r for r in RISKS if r in risks):
        answer = risks[risk]
        if not isinstance(answer, dict) or set(answer) not in ANSWERS:
            problems.append(f"{name} {risk}: needs `defence` and `tests` (and `accepted` if risk is left), or `not_applicable`")
            continue
        if not all(_text(v) for k, v in answer.items() if k != "tests"):
            problems.append(f"{name} {risk}: an answer is empty")
        if "defence" in answer:
            if not isinstance(answer["tests"], list) or not answer["tests"]:
                problems.append(f"{name} {risk}: a defence needs at least one test")
            else:
                problems += [f"{name} {risk}: test {t} doesn't exist" for t in answer["tests"] if t not in tests]

    left = card["before_live"]
    if not isinstance(left, list) or not all(_text(item) for item in left):
        problems.append(f"{name}: `before_live` must be a list, empty once everything is done")
    elif starts and left:
        problems.append(f"{name}: its container would start with {len(left)} item(s) left under `before_live`")
    return problems


def validate(data: Any, registry: Registry, containers: set[str], tests: set[str]) -> list[str]:
    """Every problem with the cards, as one line each. An empty list means they pass."""
    if not isinstance(data, dict) or set(data) != {"risks", "agents"} or not isinstance(data["agents"], dict):
        return ["expected exactly `risks` and `agents`"]
    problems = []
    if not isinstance(data["risks"], dict) or tuple(data["risks"]) != RISKS:
        problems.append(f"`risks` must name {RISKS[0]} to {RISKS[-1]} in order")
    cards = data["agents"]
    for name in sorted((set(cards) | containers) - set(registry.agents)):
        problems.append(f"{name}: not in config/agents.yaml")
    for name, agent in registry.agents.items():
        if name in cards:
            problems += _card_problems(name, cards[name], agent, name in containers, tests)
        elif name in containers or any(access(agent).values()):
            problems.append(f"{name}: has access or a container but no threat card (docs/threat-model.md)")
    return problems


def load(path: Path = CARDS) -> Any:
    return yaml.safe_load(path.read_text())
