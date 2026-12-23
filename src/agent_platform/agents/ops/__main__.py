"""`python -m agent_platform.agents.ops`: run the ops agent (B103). Everything it needs is mounted at /agent."""

from __future__ import annotations

import argparse
import time
from datetime import UTC, datetime
from pathlib import Path

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError, Identity
from agent_platform.agents.ops.jobs import Ops
from agent_platform.evals import claude
from agent_platform.evals import ops as evals
from agent_platform.identity import registry

EVERY = 60.0


def say(line: str) -> None:
    print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}", flush=True)


def cases(path: Path) -> list[evals.Case]:
    try:
        return evals.load(path)
    except (OSError, ValueError) as exc:  # a bad test must not keep the agent from starting
        say(f"no test cases: {type(exc).__name__}: {exc}")
        return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.agents.ops", description=__doc__.splitlines()[0])
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    parser.add_argument("--config", type=Path, default=Path("/agent/config"))
    parser.add_argument("--prompts", type=Path, default=Path("/agent/prompts"))
    parser.add_argument("--once", action="store_true", help="look once and stop")
    args = parser.parse_args(argv)

    me = registry.load(args.config / "agents.json").get("ops")
    if me is None:
        say("ops is not in the registry, or is switched off")
        return 1
    appliance = Appliance(Identity(args.identity))
    ops = Ops(appliance, context.load(args.config / "context.yaml"), me.claude_budget_usd_month, args.prompts, log=say)
    exam = claude.Exam(ops, cases(args.config / "ops-eval.yaml"))
    last = None
    while True:
        try:
            appliance.identity.wait(60)
            ops.tick()
            state = "working"
        except ApplianceError as exc:
            # 403 is what the kill switch looks like from here.
            state = "refused: the kill switch is probably on" if exc.status == 403 else f"failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - try again next minute; the alerts don't depend on this
            state = f"failed: {type(exc).__name__}: {exc}"
        if state == "working":
            try:
                exam.tick()  # after the agent's own work, and never able to stop it (B174)
            except Exception as exc:  # noqa: BLE001
                say(f"Claude's test stopped for a day: {type(exc).__name__}: {exc}")
        if state != last:  # once per change, not once a minute
            say(state)
            last = state
        if args.once:
            return 0 if state == "working" else 1
        time.sleep(EVERY)


if __name__ == "__main__":
    raise SystemExit(main())
