"""Stop a pull request that doesn't say where it sits on the roadmap (decision B254).

Its description needs a line `Roadmap: <item id>`, or `Roadmap: none, <why>`. Whatever it newly
marks as built in the decision record has to be listed on that item, so that the roadmap changes with
it. tests/test_roadmap.py then checks that the whole list agrees with the record.

Not asked of Dependabot, or of a change to records and documents only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
ITEMS = "roadmap/items.yaml"
RECORD = "docs/decisions/enforcement.yaml"
LINE = re.compile(r"^Roadmap:(.*)$", re.M | re.I)
BUILT = ("built", "deployed")


def records_only(path: str) -> bool:
    return path.endswith(".md") or path.startswith(("docs/", "roadmap/"))


def problems(body: str, author: str, changed: list[str], items: list[dict], before: dict, after: dict) -> list[str]:
    newly = sorted(d for d, e in after.items() if e["state"] in BUILT and before.get(d, {}).get("state") not in BUILT)
    if author == "dependabot[bot]" or (not newly and all(records_only(p) for p in changed)):
        return []
    lines = [found.strip() for found in LINE.findall(re.sub(r"<!--.*?-->", "", body, flags=re.S))]
    if len(lines) != 1 or not lines[0]:
        return ["The description needs one line `Roadmap: <item id>`, or `Roadmap: none, <why>`."]
    name, _, why = lines[0].partition(",")
    if name.strip().lower() == "none":
        return [] if why.strip() else ["`Roadmap: none` needs a reason after a comma."]
    item = next((i for i in items if i["id"] == lines[0]), None)
    if item is None:
        return [f"{lines[0]!r} isn't an id in {ITEMS}."]
    missing = [d for d in newly if d not in item.get("decisions", [])]
    if missing:
        return [f"This marks {', '.join(missing)} as built. Add it to `decisions` on {item['id']} in {ITEMS}, "
                "and say whether the item is now `built: true` or `partly: true`."]
    return []


def description(url: str) -> str:
    """As it is now, not as it was when this run started, so that a re-run sees a line added since."""
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {os.environ['GH_TOKEN']}"}
    request = urllib.request.Request(url, headers=headers)  # the address GitHub gave for this pull request
    with urllib.request.urlopen(request, timeout=30) as reply:  # noqa: S310 # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        return json.load(reply)["body"] or ""


def main() -> int:
    pull = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()).get("pull_request")
    if pull is None:  # a push to main: the pull request was checked before it merged
        return 0

    def git(*args: str) -> str:
        # HEAD is GitHub's trial merge, so its first parent is main as it is now.
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout

    found = problems(description(pull["url"]), pull["user"]["login"],
                     git("diff", "--no-renames", "--name-only", "HEAD^1", "HEAD").splitlines(),
                     yaml.safe_load((ROOT / ITEMS).read_text())["items"],
                     yaml.safe_load(git("show", f"HEAD^1:{RECORD}")), yaml.safe_load((ROOT / RECORD).read_text()))
    for problem in found:
        print(f"::error::{problem}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
