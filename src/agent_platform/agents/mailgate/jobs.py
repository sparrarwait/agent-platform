"""One approved email: check it against the rules, send it once, and record what happened."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.agents.mailgate import fill, send
from agent_platform.agents.mailgate import rules as mail_rules
from agent_platform.pages import notice

NAME = "mailgate"
ACTOR = f"spiffe://platform/agent/{NAME}"
ASK, ANSWER = "ask.json", "answer.json"
SENDING, SENT, FAILED = "mailgate.sending", "mailgate.sent", "mailgate.failed"


def _notice(draft: dict[str, str], private: Path | None, today: Any) -> tuple[str, str, tuple[str, bytes]]:
    """The notice as it goes: your name in the words, and Oracle's form filled in."""
    try:
        notice.check_start(draft["start"], today)
    except ValueError as exc:
        raise mail_rules.Refused(str(exc)) from None
    if private is None or not (private / notice.BLANK).is_file() or not (private / notice.DETAILS).is_file():
        raise mail_rules.Refused("your details aren't set up: scripts/mail-account.sh details")
    you = notice.read_details(private)
    form = fill.filled(private, notice.fields(you, draft["start"], f"{today.day} {today:%B %Y}"))
    return (*notice.words(draft["start"], you["first_name"]), (notice.ATTACHMENT, form))


def gate(raw: bytes, sha: str, rules: mail_rules.Rules, journal: Any, keys: Path,
         deliver: Callable[..., None], now: Callable[[], datetime] = lambda: datetime.now(UTC),
         private: Path | None = None) -> dict[str, str]:
    """Returns what happened: refused, sent, failed or unsure, with words for the owner.

    `deliver(provider, to, subject, body, attachment)` does the sending; the attachment is a name and bytes, or None.
    `private` is the folder with your details and the blank form. The journal gets the type, the account
    and the draft's fingerprint, never an address or a word of the email.
    """
    done = {"sha": sha, "state": "refused", "note": ""}
    try:
        if notice.fingerprint(raw, private) != sha:
            raise mail_rules.Refused("the draft, your details or the form changed after you approved it")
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
        subject, body, attachment = draft["subject"], draft["body"], None
        if kind.form:
            subject, body, attachment = _notice(draft, private, now().date())
    except mail_rules.Refused as exc:
        return {**done, "note": str(exc)}
    except (OSError, ValueError, KeyError) as exc:
        return {**done, "note": f"your own address or details couldn't be read ({type(exc).__name__})"}
    record = {"draft": draft["id"], "type": draft["type"], "account": kind.account, "sha256": sha,
              "to_owner": draft["to"] == mail_rules.OWNER}
    journal.append(ACTOR, SENDING, record)  # written first, so a run that dies can't send twice
    try:
        deliver(rules.accounts[kind.account]["provider"], to, subject, body, attachment)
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
