"""`python -m agent_platform.agents.news`: run the news agent (B167). Everything it needs is mounted at /agent."""

from __future__ import annotations

import argparse
import time
from datetime import UTC, datetime
from pathlib import Path

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError, Identity
from agent_platform.agents.news.jobs import News, load_config
from agent_platform.agents.web import Site
from agent_platform.identity import registry

EVERY = 60.0


def say(line: str) -> None:
    print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.agents.news", description=__doc__.splitlines()[0])
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    parser.add_argument("--config", type=Path, default=Path("/agent/config"))
    parser.add_argument("--prompts", type=Path, default=Path("/agent/prompts"))
    parser.add_argument("--prices", type=Path, default=Path("/prices/shares.json"))
    parser.add_argument("--once", action="store_true", help="look once and stop")
    args = parser.parse_args(argv)

    me = registry.load(args.config / "agents.json").get("news")
    if me is None:
        say("doing nothing: switched off in config/agents.yaml")
        while not args.once:  # the playbook replaces this container when that changes
            time.sleep(3600)
        return 1
    appliance = Appliance(Identity(args.identity))
    news = News(appliance, Site(appliance.identity, me.egress, fetched=me.gateway_fetch).get, load_config(args.config / "news.yaml"),
                context.load(args.config / "context.yaml"), me.claude_budget_usd_month, args.prompts, args.prices, log=say)
    last = None
    while True:
        try:
            appliance.identity.wait(60)
            news.tick()
            state = "working"
        except ApplianceError as exc:
            # 403 is what the kill switch looks like from here.
            state = "refused: the kill switch is probably on" if exc.status == 403 else f"failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - try again later; nothing depends on this week's digest
            state = f"failed: {type(exc).__name__}: {exc}"
        if state != last:  # once per change, not once a minute
            say(state)
            last = state
        if args.once:
            return 0 if state == "working" else 1
        time.sleep(EVERY)


if __name__ == "__main__":
    raise SystemExit(main())
