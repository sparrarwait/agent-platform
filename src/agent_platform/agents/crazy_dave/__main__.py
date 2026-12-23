"""`python -m agent_platform.agents.crazy_dave`: read the week's posts, record the ideas, stop (B200).

Started once a week by agent_platform.host.crazy_dave. Exit codes: 0 the list is in the journal, 3 the
gateway refused it (the kill switch is probably on), 1 anything else.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError, Identity
from agent_platform.agents.crazy_dave.jobs import NAME, Dave, load_config
from agent_platform.agents.web import Site
from agent_platform.identity import registry

REFUSED = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.agents.crazy_dave", description=__doc__.splitlines()[0])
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
        Dave(appliance, Site(appliance.identity, me.egress).get, load_config(args.config / "crazy-dave.yaml"),
             context.load(args.config / "context.yaml"), args.prompts).run()
    except (ApplianceError, RuntimeError) as exc:
        print(f"STOPPED  {exc}", file=sys.stderr)
        return REFUSED if getattr(exc, "status", 0) == 403 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
