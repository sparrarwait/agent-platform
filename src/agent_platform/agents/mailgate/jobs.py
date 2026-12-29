"""One approved email: check it against the rules, send it once, and record what happened."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.agents.mailgate import rules as mail_rules
from agent_platform.agents.mailgate import send

NAME = "mailgate"
ACTOR = f"spiffe://platform/agent/{NAME}"
ASK, ANSWER = "ask.json", "answer.json"
SENDING, SENT, FAILED = "mailgate.sending", "mailgate.sent", "mailgate.failed"


def gate(raw: bytes, sha: str, rules: mail_rules.Rules, journal: Any, keys: Path,
         deliver: Callable[[str, str, str, str], None], now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> dict[str, str]:
    """Returns what happened: refused, sent, failed or unsure, with words for the owner.

    `deliver(provider, to, subject, body)` does the sending. The journal gets the type, the account
    and the draft's fingerprint, never an address or a word of the email.
    """
    done = {"sha": sha, "state": "refused", "note": ""}
    try:
        if hashlib.sha256(raw).hexdigest() != sha:
            raise mail_rules.Refused("the draft changed after you approved it")
        draft, kind = mail_rules.check(rules, raw)
        earlier = list(journal.events(kind=SENDING))
        if any(sha == e.payload.get("sha256") or draft["id"] == e.payload.get("draft") for e in earlier):
            raise mail_rules.Refused("this one has already been tried, and it goes only once")
        day = (now() - timedelta(hours=24)).isoformat()
        if sum(e.at >= day for e in earlier) >= rules.daily_limit:
            raise mail_rules.Refused(f"the limit of {rules.daily_limit} emails in 24 hours is reached")
        to = draft["to"]
        if to == mail_rules.OWNER:
            to = json.loads((keys / "owner.json").read_text())["address"]
        if not mail_rules.ADDRESS.fullmatch(to):
            raise mail_rules.Refused("your own address isn't set up: scripts/mail-account.sh owner")
    except mail_rules.Refused as exc:
        return {**done, "note": str(exc)}
    except (OSError, ValueError, KeyError) as exc:
        return {**done, "note": f"your own address couldn't be read ({type(exc).__name__})"}
    record = {"draft": draft["id"], "type": draft["type"], "account": kind.account, "sha256": sha}
    journal.append(ACTOR, SENDING, record)  # written first, so a run that dies can't send twice
    try:
        deliver(rules.accounts[kind.account]["provider"], to, draft["subject"], draft["body"])
    except FileNotFoundError:
        state, note = "failed", "that account isn't set up yet: scripts/mail-account.sh"
    except send.NotSent as exc:
        state, note = "failed", str(exc)
    except send.Unsure as exc:
        state, note = "unsure", f"{exc}. It may have gone: check the account before writing it again."
    else:
        journal.append(ACTOR, SENT, record)
        return {**done, "state": "sent"}
    journal.append(ACTOR, FAILED, {**record, "unsure": state == "unsure"})
    return {**done, "state": state, "note": note}
