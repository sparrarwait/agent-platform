"""`python -m agent_platform.agents.mailgate`: send the one approved email in /ask, then stop (B345).

Started by agent_platform.host.mailgate. Exit codes: 0 the answer is in /answer, 3 the gateway
refused it (the kill switch is probably on), 1 anything else.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_platform.agents.appliance import Appliance, ApplianceError, Identity
from agent_platform.agents.journal import RemoteJournal
from agent_platform.agents.mailgate import jobs, send
from agent_platform.agents.mailgate import rules as mail_rules
from agent_platform.identity import registry
from agent_platform.journal import JournalError

REFUSED = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.agents.mailgate", description=__doc__.splitlines()[0])
    parser.add_argument("--identity", type=Path, default=Path("/identity"))
    parser.add_argument("--config", type=Path, default=Path("/agent/config"))
    parser.add_argument("--ask", type=Path, default=Path("/ask"))
    parser.add_argument("--answer", type=Path, default=Path("/answer"))
    parser.add_argument("--keys", type=Path, default=Path("/keys"))
    parser.add_argument("--private", type=Path, default=Path("/private"))
    args = parser.parse_args(argv)
    if registry.load(args.config / "agents.json").get(jobs.NAME) is None:
        print("STOPPED  switched off in config/agents.yaml", file=sys.stderr)
        return 1
    ask = json.loads((args.ask / jobs.ASK).read_text())
    rules = mail_rules.load(args.config / "mail.json")
    appliance = Appliance(Identity(args.identity))

    def deliver(provider: str, to: str, subject: str, body: str, attachment: send.Attachment) -> None:
        send.SENDERS[provider](appliance.identity, args.keys, to, subject, body, attachment)

    try:
        appliance.identity.wait(60)
        answer = jobs.gate(ask["draft"].encode(), ask["sha256"], rules, RemoteJournal(appliance, jobs.ACTOR), args.keys, deliver,
                           private=args.private)
    except (ApplianceError, JournalError) as exc:
        print(f"STOPPED  {exc}", file=sys.stderr)
        return REFUSED if getattr(exc, "status", 0) == 403 else 1
    (args.answer / jobs.ANSWER).write_text(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
