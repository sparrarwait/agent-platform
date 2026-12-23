"""Every agent that can do anything has a complete threat card, and passes it before it starts (B155)."""

from __future__ import annotations

import copy

import pytest
import yaml

from agent_platform import compliance, threats
from agent_platform.identity import registry as registry_mod

REGISTRY = registry_mod.load()
CONTAINERS = threats.starting_containers(yaml.safe_load(threats.AGENTS_COMPOSE.read_text()))
TESTS = compliance.existing_tests()


@pytest.fixture
def cards():
    return copy.deepcopy(threats.load())


def problems(data, registry=REGISTRY, containers=CONTAINERS):
    return threats.validate(data, registry, containers, TESTS)


def test_every_agent_with_access_has_a_complete_threat_card(cards):
    found = problems(cards)
    assert not found, "config/agent-threats.yaml:\n" + "\n".join(found)


def _registry(name, **changes):
    raw = yaml.safe_load(registry_mod.DEFAULT_PATH.read_text())
    next(a for a in raw["agents"] if a["name"] == name).update(changes)
    return registry_mod.parse(raw)


@pytest.mark.parametrize("change", [
    {"egress": ["example.org"]}, {"services": ["journal"]}, {"claude_budget_usd_month": 1},
])
def test_an_agent_given_any_access_needs_a_card(cards, change):
    cards["agents"].pop("newsletter", None)
    assert any(p.startswith("newsletter: has access") for p in problems(cards, _registry("newsletter", **change)))


def test_new_access_means_going_through_the_card_again(cards):
    wider = _registry("ops", egress=["example.org"])
    assert any("ops: its access" in p for p in problems(cards, wider))


def test_an_agent_cannot_start_with_work_left_on_its_card(cards):
    cards["agents"]["execution"]["before_live"] = ["one more thing"]
    assert not problems(cards, containers=CONTAINERS - {"execution"})
    assert any("would start" in p for p in problems(cards, containers=CONTAINERS | {"execution"}))


def test_a_container_behind_a_profile_is_not_started():
    compose = {"services": {"on": {"image": "x"}, "off": {"image": "x", "profiles": ["later"]}}}
    assert threats.starting_containers(compose) == {"on"}


@pytest.mark.parametrize(("spoil", "expected"), [
    (lambda c: c["risks"].pop("ASI07"), "ASI07 is unanswered"),
    (lambda c: c["risks"].update(ASI11={"not_applicable": "x"}), "ASI11 is not one of the ten"),
    (lambda c: c["risks"]["ASI02"].update(tests=[]), "needs at least one test"),
    (lambda c: c["risks"]["ASI02"].update(tests=["test_threats.py::test_gone"]), "doesn't exist"),
    (lambda c: c["risks"]["ASI02"].pop("tests"), "needs `defence` and `tests`"),
    (lambda c: c["risks"].update(ASI02={"not_applicable": " "}), "an answer is empty"),
    (lambda c: c.update(worst_case=""), "`worst_case` is empty"),
    (lambda c: c.update(reviewed="soon"), "must be a date"),
    (lambda c: c.update(before_live=None), "must be a list"),
    (lambda c: c.pop("untrusted_input"), "a card has exactly"),
])
def test_an_incomplete_card_is_refused(cards, spoil, expected):
    spoil(cards["agents"]["ops"])
    assert any(expected in p for p in problems(cards)), problems(cards)


def test_a_card_or_container_for_an_unknown_agent_is_refused(cards):
    cards["agents"]["ghost"] = cards["agents"]["ops"]
    assert "ghost: not in config/agents.yaml" in problems(cards)
    assert "stray: not in config/agents.yaml" in problems(cards, containers=CONTAINERS | {"stray"})
