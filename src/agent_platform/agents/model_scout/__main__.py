"""`python -m agent_platform.agents.model_scout`: map the field, and once a month report on it, then stop (B218, B423).

Started every Wednesday and on the 2nd by agent_platform.host.model_scout.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from agent_platform import context
from agent_platform.agents import one_run
from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model_scout.jobs import NAME, Scout, known_models, load_config
from agent_platform.agents.web import SiteError
from agent_platform.identity import registry


def _run(appliance: Appliance, get: Callable[[str], str], me: registry.Agent, config: Path, prompts: Path) -> None:
    known, using = known_models(config / "models.yaml")
    Scout(appliance, get, load_config(config / "model-scout.yaml"), context.load(config / "context.yaml"),
          prompts, known, using, me.claude_budget_usd_month).run()


def main(argv: list[str] | None = None) -> int:
    return one_run.main(argv, NAME, "agent_platform.agents.model_scout", __doc__.splitlines()[0], _run,
                        (ApplianceError, SiteError))


if __name__ == "__main__":
    raise SystemExit(main())
