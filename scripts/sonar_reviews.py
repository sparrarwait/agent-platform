"""Mark the findings in config/sonar-reviews.json in SonarQube Cloud (B248).

Chris approves each batch by merging the file. Run it through scripts/sonar-reviews.sh, which takes
the file from main and the key from the Mac's Keychain. The key arrives on standard input.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

SITE = "https://sonarcloud.io/api"
VERDICTS = {"falsepositive": "false alarm", "accept": "accepted"}
Send = Callable[[str, dict | None, str], dict]


def send(path: str, form: dict | None, key: str) -> dict:
    request = urllib.request.Request(  # noqa: S310 - SITE is fixed and https
        f"{SITE}/{path}", data=urllib.parse.urlencode(form).encode() if form else None,
        headers={"Authorization": f"Bearer {key}"} if key else {})
    # The address always starts with SITE, so no other scheme (file://) can be asked for.
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        return json.load(answer)


def still_open(project: str, call: Send, key: str) -> dict[str, str]:
    """Every finding nobody has dealt with: its key, and where it is."""
    found: dict[str, str] = {}
    page = 1
    while True:
        query = urllib.parse.urlencode({"componentKeys": project, "resolved": "false", "ps": 500, "p": page})
        answer = call(f"issues/search?{query}", None, key)
        for issue in answer["issues"]:
            found[issue["key"]] = f"{issue['rule']} {issue['component'].split(':', 1)[-1]}:{issue.get('line', '')}"
        if not answer["issues"] or page * 500 >= answer["paging"]["total"]:
            return found
        page += 1


def apply(held: dict, key: str, call: Send = send, say: Callable[[str], None] = print) -> int:
    """Mark what is listed and still open. With no key, only say what would happen."""
    waiting = still_open(held["project"], call, key)
    done = failed = 0
    for review in held["reviews"]:
        for finding, where in review["findings"].items():
            if waiting.pop(finding, None) is None:
                continue
            if key:
                try:
                    call("issues/do_transition",
                         {"issue": finding, "transition": review["verdict"], "comment": review["reason"]}, key)
                except OSError as error:
                    failed += 1
                    say(f"FAIL  {where}: {error}")
                    continue
            done += 1
    say(f"{'Marked' if key else 'Would mark'} {done} findings. {failed} failed.")
    if waiting:
        say(f"{len(waiting)} open findings are not in the list, so they still need a look:")
        for where in sorted(waiting.values()):
            say(f"  {where}")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("reviews", type=Path)
    parser.add_argument("--list", action="store_true", help="change nothing, and need no key")
    args = parser.parse_args(argv)
    key = "" if args.list else sys.stdin.readline().strip()
    if not args.list and not key:
        print("No SonarQube key arrived. Nothing was changed.", file=sys.stderr)
        return 1
    return apply(json.loads(args.reviews.read_text()), key)


if __name__ == "__main__":
    sys.exit(main())
