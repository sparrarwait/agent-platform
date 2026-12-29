"""The code the reading agents share. What each does with it is tested with that agent."""

from __future__ import annotations

import ast
from pathlib import Path

from agent_platform.agents import reading


def test_the_shared_code_knows_no_agent():
    """Sharing must not be a way for one agent to reach another's code, sites or settings."""
    tree = ast.parse(Path(reading.__file__).read_text())
    used = {f"{n.module}.{a.name}" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert {u for u in used if u.startswith("agent_platform.")} == {
        "agent_platform.context", "agent_platform.agents.appliance.Appliance", "agent_platform.agents.appliance.ApplianceError",
        "agent_platform.agents.model.Block", "agent_platform.agents.model.ModelRefused", "agent_platform.agents.model.Models"}


def test_a_code_fence_round_json_is_taken_off():
    assert reading.unfence('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert reading.unfence(' {"a": 1} ') == '{"a": 1}'
