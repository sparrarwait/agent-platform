"""Has anything appeared in the Azure account? (B370)

The account is kept for the mail app's directory and for ideas to be explored later. Nothing runs
there yet, so anything at all inside it, a second subscription, or a subscription that can be charged,
is something you should hear about.

The Mac signs in as its own app, which holds Reader over the whole directory and can change nothing.
The daily infrastructure check (infrastructure.py) asks, and code alone decides.

    python -m agent_platform.host.azure_watch setup --file /Users/platform/data/azure/watch.json
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_platform.host.patching import CheckError

LOGIN = "https://login.microsoftonline.com"
MANAGE = "https://management.azure.com"
GUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
REFUSALS = (400, 401, 403)
OFF = ("Disabled", "Deleted")
Ask = Callable[..., Any]


class Refused(Exception):
    """Azure answered, and said no."""


def ask(url: str, form: dict[str, str] | None = None, token: str = "") -> Any:
    """One request to one of the two addresses above."""
    if not url.startswith((LOGIN + "/", MANAGE + "/")):
        raise CheckError("Azure's answer pointed somewhere else")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = urllib.parse.urlencode(form).encode() if form else None
    request = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310 - checked above
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:  # noqa: S310 # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            return json.load(reply)
    except urllib.error.HTTPError as exc:
        if exc.code in REFUSALS:
            raise Refused(str(exc.code)) from None
        raise CheckError(f"Azure answered HTTP {exc.code}") from None
    except (OSError, ValueError) as exc:
        raise CheckError(f"Azure couldn't be asked ({type(exc).__name__})") from None


def _every(url: str, token: str, asking: Ask) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for _ in range(20):
        page = asking(url, token=token)
        found += page["value"]
        url = page.get("nextLink", "")
        if not url:
            return found
    raise CheckError("Azure listed more than can be right for an empty account")


def _signin(path: Path) -> Path:
    """Reads and writes only a file called watch.json, whatever a command line says."""
    path = path.resolve()
    if path.name != "watch.json":
        raise CheckError("the Azure sign-in is in a file called watch.json")
    return path


def check(path: Path, asking: Ask = ask) -> dict[str, str]:
    """What is there that shouldn't be. Nothing found is an empty answer."""
    try:
        you = json.loads(_signin(path).read_text())
        tenant, client, secret = you["tenant_id"], you["client_id"], you["client_secret"]
        if not (GUID.fullmatch(tenant) and GUID.fullmatch(client)):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise CheckError("the Azure sign-in on the Mac can't be read: scripts/azure-watch.sh") from None
    try:
        token = asking(f"{LOGIN}/{tenant}/oauth2/v2.0/token", form={
            "grant_type": "client_credentials", "client_id": client, "client_secret": secret,
            "scope": f"{MANAGE}/.default"})["access_token"]
        # Reading the top of the directory shows the Reader role is still there. Without it an empty
        # list of subscriptions would only mean we are no longer shown them.
        asking(f"{MANAGE}/providers/Microsoft.Management/managementGroups/{tenant}?api-version=2020-05-01", token=token)
        out = {}
        subs = _every(f"{MANAGE}/subscriptions?api-version=2022-12-01", token, asking)
        live = [s for s in subs if s.get("state") not in OFF]
        if len(live) > 1:
            out["more"] = f"there are {len(live)} Azure subscriptions switched on, and there should be one at most"
        for sub in subs:
            name = str(sub["subscriptionId"])[:8]
            if not GUID.fullmatch(sub["subscriptionId"]):
                raise CheckError("Azure's answer couldn't be read")
            if sub.get("state") not in OFF and (sub.get("subscriptionPolicies") or {}).get("spendingLimit") != "On":
                out[f"limit-{name}"] = f"Azure subscription {name} has no spending limit, so it can be charged"
            things = _every(f"{MANAGE}/subscriptions/{sub['subscriptionId']}/resources?api-version=2021-04-01",
                            token, asking)
            if things:
                out[f"things-{name}"] = f"{len(things)} things exist in Azure subscription {name}, where none should"
        return out
    except Refused:
        return {"refused": "Azure refused the Mac's look: its key has run out, or its access was taken away"}
    except (KeyError, TypeError, AttributeError):
        raise CheckError("Azure's answer couldn't be read") from None


def setup(path: Path, prompt: Callable[[str], str] = input, hidden: Callable[[str], str] = getpass.getpass,
          asking: Ask = ask, again: bool = False) -> int:
    path = _signin(path)
    if path.exists() and not again:
        print("      The Azure sign-in was already given. Looking with it.")
        return _look(path, asking)
    you = {"tenant_id": prompt("Azure Directory (tenant) ID, from Bitwarden: ").strip(),
           "client_id": prompt('Application (client) ID of "Platform watch", from Bitwarden: ').strip()}
    if not all(GUID.fullmatch(v) for v in you.values()):
        raise SystemExit("Nothing was changed: an ID looks like 12345678-1234-1234-1234-123456789012.")
    you["client_secret"] = hidden('"Platform watch" client secret value, from Bitwarden (nothing shows as you type): ').strip()
    if not you["client_secret"]:
        raise SystemExit("Nothing was changed: the secret is needed.")
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump(you, out)
    return _look(path, asking)


def _look(path: Path, asking: Ask) -> int:
    try:
        found = check(path, asking)
    except CheckError as exc:
        print(f"FAIL  kept, but the first look didn't work: {exc}")
        return 1
    for what in found.values():
        print(f"      {what}")
    print("FAIL  kept. There is something to look at, above." if found else "PASS  kept, and there is nothing in Azure to look at.")
    return 1 if found else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.azure_watch", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    given = commands.add_parser("setup")
    given.add_argument("--file", type=Path, required=True)
    given.add_argument("--again", action="store_true", help="ask for the sign-in even if one is kept")
    args = parser.parse_args(argv)
    return setup(args.file, again=args.again)


if __name__ == "__main__":
    sys.exit(main())
