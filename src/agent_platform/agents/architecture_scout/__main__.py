"""`python -m agent_platform.agents.architecture_scout`: map the field, suggest what to change, stop (B210).

Started once a month by agent_platform.host.architecture_scout.
"""

from __future__ import annotations

from agent_platform import context
from agent_platform.agents import one_run
from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.architecture_scout.jobs import NAME, Scout, load_config


def main(argv: list[str] | None = None) -> int:
    return one_run.main(
        argv, NAME, "agent_platform.agents.architecture_scout", __doc__.splitlines()[0],
        lambda appliance, get, me, config, prompts: Scout(
            appliance, get, load_config(config / "architecture-scout.yaml"), context.load(config / "context.yaml"),
            me.claude_budget_usd_month, prompts).run(),
        (ApplianceError, RuntimeError))


if __name__ == "__main__":
    raise SystemExit(main())
