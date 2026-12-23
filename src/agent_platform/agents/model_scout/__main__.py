"""`python -m agent_platform.agents.model_scout`: look for new models, record the report, stop (B218).

Started once a month by agent_platform.host.model_scout. Exit codes: 0 the report is in the journal, 3 the
gateway refused it (the kill switch is probably on), 1 anything else.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError, Identity
from agent_platform.agents.model_scout.jobs import NAME, Scout, known_models, load_config
from agent_platform.agents.web import Site, SiteError
from agent_platform.identity import registry

REFUSED = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.agents.model_scout", description=__doc__.splitlines()[0])
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    parser.add_argument("--config", type=Path, default=Path("/agent/config"))
    parser.add_argument("--prompts", type=Path, default=Path("/agent/prompts"))
    args = parser.parse_args(argv)
    me = registry.load(args.config / "agents.json").get(NAME)
    if me is None:
        print("STOPPED  switched off in config/agents.yaml", file=sys.stderr)
        return 1
    appliance = Appliance(Identity(args.identity))
    try:
        appliance.identity.wait(60)
        known, using = known_models(args.config / "models.yaml")
        Scout(appliance, Site(appliance.identity, me.egress).get, load_config(args.config / "model-scout.yaml"),
              context.load(args.config / "context.yaml"), args.prompts, known, using).run()
    except (ApplianceError, SiteError) as exc:
        print(f"STOPPED  {exc}", file=sys.stderr)
        return REFUSED if getattr(exc, "status", 0) == 403 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
