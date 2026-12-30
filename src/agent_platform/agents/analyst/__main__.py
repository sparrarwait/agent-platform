"""`python -m agent_platform.agents.analyst`: answer the one question in /ask, then stop (B269).

Started by agent_platform.host.analyst. Exit codes: 0 the answer is in /answer and the journal, 3 the
gateway refused it (the kill switch is probably on), 1 anything else.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_platform import context
from agent_platform.agents.analyst.jobs import ANSWER, ASK, NAME, Analyst
from agent_platform.agents.appliance import Appliance, ApplianceError, Identity
from agent_platform.identity import registry

REFUSED = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.agents.analyst", description=__doc__.splitlines()[0])
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    parser.add_argument("--config", type=Path, default=Path("/agent/config"))
    parser.add_argument("--prompts", type=Path, default=Path("/agent/prompts"))
    parser.add_argument("--ask", type=Path, default=Path("/ask"))
    parser.add_argument("--answer", type=Path, default=Path("/answer"))
    args = parser.parse_args(argv)
    me = registry.load(args.config / "agents.json").get(NAME)
    if me is None:
        print("STOPPED  switched off in config/agents.yaml", file=sys.stderr)
        return 1
    ask = json.loads((args.ask / ASK).read_text())
    appliance = Appliance(Identity(args.identity))
    try:
        appliance.identity.wait(60)
        Analyst(appliance, context.load(args.config / "context.yaml"), args.prompts,
                claude_budget_usd=me.claude_budget_usd_month).run(ask, args.answer / ANSWER)
    except ApplianceError as exc:
        print(f"STOPPED  {exc}", file=sys.stderr)
        return REFUSED if exc.status == 403 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
