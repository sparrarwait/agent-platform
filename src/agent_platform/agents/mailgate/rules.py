"""What may be sent, from which account, to whom (decision B345), and the form of a draft.

Standard library only: the gate reads the rules as JSON, and the Mac and the tests share this.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_platform.pages import notice

OWNER = "owner"  # stands for the owner's own address, which only the Mac holds
PROVIDERS = ("gmail", "outlook")
NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
ID = re.compile(r"[a-z]{12}")
DRAFT_KEYS = ("id", "type", "to", "subject", "body", "at")
MOST_SUBJECT, MOST_BODY, MOST_DRAFT = 200, 20_000, 100_000


class Refused(ValueError):
    """Why something may not be sent, in words for the owner. It never holds an address."""


@dataclass(frozen=True)
class Kind:
    name: str
    account: str
    to: tuple[str, ...]
    form: str = ""  # the one form this type attaches, if any
    unasked: bool = False  # goes without your Send (B349)


@dataclass(frozen=True)
class Rules:
    daily_limit: int
    accounts: dict[str, dict[str, str]]  # name and provider
    types: dict[str, Kind]


def parse(data: Any) -> Rules:
    """The rules, checked strictly. A mistake in them stops all sending."""
    if not isinstance(data, dict) or set(data) != {"version", "daily_limit", "accounts", "types"} or data["version"] != 1:
        raise Refused("the mail rules aren't in the expected form")
    limit = data["daily_limit"]
    if type(limit) is not int or not 0 <= limit <= 50:
        raise Refused("daily_limit must be 0 to 50")
    accounts = data["accounts"]
    for key, account in accounts.items():
        if not NAME.fullmatch(key) or set(account) != {"name", "provider"} or account["provider"] not in PROVIDERS:
            raise Refused(f"account {key} needs a name and a known provider")
    types = {}
    for key, entry in data["types"].items():
        if not NAME.fullmatch(key) or set(entry) - {"form", "unasked"} != {"name", "account", "to"} or entry["account"] not in accounts:
            raise Refused(f"type {key} needs a name, a listed account and who it may write to")
        to = entry["to"]
        if not to or not all(isinstance(a, str) and (a == OWNER or ADDRESS.fullmatch(a)) for a in to):
            raise Refused(f"type {key} may write only to whole addresses, or {OWNER}")
        if entry.get("form", notice.FORM) != notice.FORM:
            raise Refused(f"type {key} names a form that isn't known")
        unasked = entry.get("unasked", False)
        if type(unasked) is not bool or (unasked and not entry.get("form")):
            raise Refused(f"type {key}: only a form's email, whose words are fixed, may go without your Send")
        types[key] = Kind(entry["name"], entry["account"], tuple(to), entry.get("form", ""), unasked)
    return Rules(limit, accounts, types)


def load(path: Path) -> Rules:
    """Reads only a file called mail.yaml or mail.json, whatever a command line says."""
    path = path.resolve()
    if path.name not in ("mail.yaml", "mail.json"):
        raise Refused("the mail rules are in a file called mail.yaml or mail.json")
    if path.suffix == ".json":
        return parse(json.loads(path.read_text()))
    import yaml  # only the repository's copy is YAML

    return parse(yaml.safe_load(path.read_text()))


def check(rules: Rules, raw: bytes) -> tuple[dict[str, str], Kind]:
    """The draft and its type, if every part of it is allowed."""
    if len(raw) > MOST_DRAFT:
        raise Refused("the draft is too big")
    try:
        draft = json.loads(raw)
    except (ValueError, RecursionError):
        raise Refused("the draft can't be read") from None
    if not isinstance(draft, dict) or set(draft) - {"start"} != set(DRAFT_KEYS) or not all(isinstance(v, str) for v in draft.values()):
        raise Refused("the draft isn't in the expected form")
    if not ID.fullmatch(draft["id"]):
        raise Refused("the draft has a bad name")
    kind = rules.types.get(draft["type"])
    if kind is None:
        raise Refused("this type of email isn't listed")
    if draft["to"] not in kind.to:
        raise Refused("this type of email may not go to that address")
    if ("start" in draft) != bool(kind.form):
        raise Refused("only a form's email has a start date")
    if kind.form:  # a form goes only with its own words, so it can't carry anything else
        try:
            expected = notice.words(draft["start"])
        except (ValueError, OverflowError):
            raise Refused("the start date can't be read") from None
        if (draft["subject"], draft["body"]) != expected:
            raise Refused("this email's words are fixed, and these aren't them")
    subject = draft["subject"]
    # A line break in a subject could add headers, such as a hidden second recipient.
    if not 0 < len(subject) <= MOST_SUBJECT or not subject.isprintable():
        raise Refused(f"the subject must be one line of 1 to {MOST_SUBJECT} characters")
    if not 0 < len(draft["body"]) <= MOST_BODY:
        raise Refused(f"the message must be 1 to {MOST_BODY} characters")
    return draft, kind
