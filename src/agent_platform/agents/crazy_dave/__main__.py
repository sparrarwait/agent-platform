"""`python -m agent_platform.agents.crazy_dave`: read the week's posts, record the ideas, stop (B200).

Started once a week by agent_platform.host.crazy_dave.
"""

from __future__ import annotations

from agent_platform import context
from agent_platform.agents import one_run
from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.crazy_dave.jobs import NAME, Dave, load_config


def main(argv: list[str] | None = None) -> int:
    return one_run.main(
        argv, NAME, "agent_platform.agents.crazy_dave", __doc__.splitlines()[0],
        lambda appliance, get, me, config, prompts: Dave(
            appliance, get, load_config(config / "crazy-dave.yaml"), context.load(config / "context.yaml"), prompts).run(),
        (ApplianceError, RuntimeError))


if __name__ == "__main__":
    raise SystemExit(main())
