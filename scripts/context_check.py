"""Ask whether a domain's file still holds when its code changes (decision B375).

`config/domains/` says which code each domain owns. A pull request that changes some of it either changes what
that file says about the domain, or has a line in its description:

    Context: gateway, security still right because <why>

Listing a new decision in the file doesn't count, because that says nothing about whether the rest is still true.
Not asked of Dependabot.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml
from roadmap_check import description

ROOT = Path(__file__).resolve().parent.parent
FOLDER = "config/domains"
SAYS = ("purpose", "principles", "explains", "cards")  # what a file says about its domain, apart from its decisions
WORDS = re.compile(r"\.md$|^learn/.*\.yaml$")  # what a page says, not how anything works
LINE = re.compile(r"^Context:(.*?)\bstill right because\b(.*)$", re.M | re.I)


def owners(path: str, files: dict[str, dict]) -> set[str]:
    """The domains that name this file, or else the closest folder above it."""
    claims = [(code, name) for name, one in files.items()
              for code in [*(c for e in one["explains"] for c in e["code"]), *one.get("other_code", [])]
              if path == code or path.startswith(f"{code}/")]
    closest = max((len(code) for code, _ in claims), default=0)
    return {name for code, name in claims if len(code) == closest}


def problems(body: str, author: str, changed: list[str], before: dict[str, dict], after: dict[str, dict]) -> list[str]:
    if author == "dependabot[bot]":
        return []
    touched: dict[str, str] = {}
    for path in (p for p in changed if not WORDS.search(p)):
        for name in owners(path, after):
            touched.setdefault(name, path)
    looked = {name.strip().lower() for names, why in LINE.findall(re.sub(r"<!--.*?-->", "", body, flags=re.S))
              if why.strip() for name in names.split(",")}
    said = {name for name in touched if any(before.get(name, {}).get(k) != after[name].get(k) for k in SAYS)}
    left = sorted(set(touched) - looked - said)
    if not left:
        return []
    return [f"This changes {name}'s code ({touched[name]}). Read {FOLDER}/{name}.yaml: is it still true?" for name in left] + [
        f"Correct what isn't. For the rest, add a line to the description: `Context: {', '.join(left)} still right because <why>`."]


def main() -> int:
    pull = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()).get("pull_request")
    if pull is None:  # a push to main: the pull request was checked before it merged
        return 0

    def git(*args: str) -> str:
        # HEAD is GitHub's trial merge, so its first parent is main as it is now.
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout

    old = git("ls-tree", "--name-only", "HEAD^1", f"{FOLDER}/").splitlines()
    before = {Path(p).stem: yaml.safe_load(git("show", f"HEAD^1:{p}")) for p in old if p.endswith(".yaml")}
    after = {p.stem: yaml.safe_load(p.read_text()) for p in (ROOT / FOLDER).glob("*.yaml")}
    changed = git("diff", "--no-renames", "--name-only", "HEAD^1", "HEAD").splitlines()
    found = problems(description(pull["url"]), pull["user"]["login"], changed, before, after)
    for problem in found:
        print(f"::error::{problem}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
