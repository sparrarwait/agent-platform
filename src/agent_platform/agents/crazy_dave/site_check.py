"""Can `crazy-dave` still read its sites? Run after an install by scripts/web-check.sh (B350).

The same requests as the weekly run, through the same route, with no model and nothing written to
the journal. So a site that refuses the gateway shows up at once and not on Saturday.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from agent_platform.agents.appliance import ApplianceError, Identity
from agent_platform.agents.crazy_dave import sources
from agent_platform.agents.crazy_dave.jobs import NAME, WEEK, Config, load_config
from agent_platform.agents.web import Site, SiteError
from agent_platform.identity import registry


def check(get: Callable[[str], str], c: Config, now: datetime, say: Callable[[str], None] = print) -> int:
    """One line for each thing the weekly run asks for. Returns how many couldn't be read."""
    since = now - WEEK
    asks = [*((f"Elite Trader {f}", lambda f=f: sources.forum(get, f, since, now)) for f in c.forums),
            ("Quantocracy", lambda: sources.blogs(get, since, now)),
            *((f"Hacker News, {s!r}", lambda s=s: sources.hacker_news(get, s, since, now)) for s in c.searches),
            ("arXiv", lambda: sources.papers(get, c.subjects, since, now))]
    bad = 0
    for name, ask in asks:
        try:
            say(f"ok       {name}: {len(ask())} posts this week")
        except (SiteError, ApplianceError) as exc:
            bad += 1
            say(f"PROBLEM  {name}: {exc}")
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    parser.add_argument("--config", type=Path, default=Path("/agent/config"))
    args = parser.parse_args(argv)
    me = registry.load(args.config / "agents.json").get(NAME)
    if me is None:
        print("PROBLEM  crazy-dave is switched off")
        return 1
    identity = Identity(args.identity)
    identity.wait(60)
    print(f"route: {'the gateway fetches' if me.gateway_fetch else 'a tunnel to each site'}")
    bad = check(Site(identity, me.egress, fetched=me.gateway_fetch).get, load_config(args.config / "crazy-dave.yaml"),
                datetime.now(UTC))
    print("FAILED: paste all of this to Claude." if bad else "PASSED: every site was read.")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
