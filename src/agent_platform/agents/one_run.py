"""The container's side of an agent that runs once and stops: Crazy Dave and the two scouts.

Each gives its own name, so it gets only its own registry entry: its sites and its budget. Exit
codes: 0 the work is in the journal, 3 the gateway refused it (the kill switch is probably on), 1
anything else.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from agent_platform.agents import trail
from agent_platform.agents.appliance import Appliance, Identity
from agent_platform.agents.web import Site
from agent_platform.identity import registry

REFUSED = 3
Job = Callable[[Appliance, Callable[[str], str], registry.Agent, Path, Path], None]  # config and prompts folders


def main(argv: list[str] | None, name: str, prog: str, description: str, job: Job,
         errors: tuple[type[Exception], ...]) -> int:
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    parser.add_argument("--config", type=Path, default=Path("/agent/config"))
    parser.add_argument("--prompts", type=Path, default=Path("/agent/prompts"))
    args = parser.parse_args(argv)
    me = registry.load(args.config / "agents.json").get(name)
    if me is None:
        print("STOPPED  switched off in config/agents.yaml", file=sys.stderr)
        return 1
    appliance = Appliance(Identity(args.identity))
    try:
        appliance.identity.wait(60)
        with trail.recorded(appliance, name, "run"):
            job(appliance, Site(appliance.identity, me.egress, fetched=me.gateway_fetch).get, me, args.config, args.prompts)
    except errors as exc:
        print(f"STOPPED  {exc}", file=sys.stderr)
        return REFUSED if getattr(exc, "status", 0) == 403 else 1
    return 0
