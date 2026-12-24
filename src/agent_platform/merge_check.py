"""Does this change bring in a known security flaw? (decision B245)

Run by GitHub on every pull request, and again on main. It compares the change with what was there
before, so a flaw published overnight in something we already run never blocks an unrelated change:
the Mac's nightly check (B235) finds that one and starts its deadline (B236).

- Packages: any known flaw in a package list that wasn't in it before.
- Container images: a serious flaw (scored 7 or more) that the image we had is without. For an image
  that is new here, one that a newer release is without.

With --all, for the nightly run on GitHub, any flaw in any package list counts, new or not.

What `config/accepted-flaws.yaml` accepts is let through until its end date (B237). Anything that
can't be checked fails.

    python -m agent_platform.merge_check --osv osv-scanner --docker docker [--base HEAD^1 | --all]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from agent_platform.host import images
from agent_platform.host.patching import CheckError, Scanner, load_accepted, parts_of, read_scan, split

ROOT = Path(__file__).resolve().parents[2]
Flaws = dict[str, dict[str, float | None]]


def package_lists(root: Path) -> list[Path]:
    return [root / "uv.lock", *sorted((root / "requirements").glob("*.txt"))]


def image_refs(root: Path) -> set[str]:
    return {ref for path in root.glob("mac/*/compose.yaml") for ref in images.every(path)}


def packages(scanner: Scanner, root: Path) -> Flaws:
    """package -> flaw -> score, over every list."""
    found: Flaws = {}
    for path in package_lists(root):
        # The scanner knows a list by its file's name, and ours aren't all called requirements.txt.
        kind = "uv.lock" if path.name == "uv.lock" else "requirements.txt"
        for name, flaws in read_scan(scanner.scan("source", "--no-resolve", "-L", f"{kind}:{path}")).items():
            found.setdefault(name, {}).update(flaws)
    return found


def new_packages(scanner: Scanner, now: Path, before: Path | None) -> Flaws:
    had = packages(scanner, before) if before else {}
    return {name: fresh for name, flaws in packages(scanner, now).items()
            if (fresh := {f: s for f, s in flaws.items() if f not in had.get(name, {})})}


def new_image(scanner: Scanner, ref: str, before: set[str]) -> tuple[dict[str, float], dict[str, float]]:
    """The serious flaws that stop this image, and those that only get a mention."""
    serious = split(scanner.image(ref, keep=False))[0]
    repo = parts_of(ref)[0]
    # Better versions: the ones we had, or for an image that is new here, any newer release.
    had = [r for r in sorted(before) if parts_of(r)[0] == repo]
    better = had or (scanner.newer(ref) if serious else [])
    avoidable: set[str] = set()
    for other in better:
        avoidable |= set(serious) - set(split(scanner.image(other, keep=False))[0])
    return ({f: s for f, s in serious.items() if f in avoidable},
            {f: s for f, s in serious.items() if f not in avoidable})


def accepted_now(entries: Sequence[dict[str, Any]], program: str, today: date) -> set[str]:
    return {e["flaw"] for e in entries if e["program"] == program and today <= e["until"]}


def say(flaws: dict[str, float | None]) -> str:
    return ", ".join(f"{f} ({'not scored' if s is None else s})" for f, s in sorted(flaws.items()))


def unpack(ref: str, to: Path) -> None:
    """What was there before: only the files that are compared."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout

    (to / "requirements").mkdir()
    for name in git("ls-tree", "-r", "--name-only", ref, "--", "mac", "requirements", "uv.lock").splitlines():
        if name.endswith(("/compose.yaml", ".txt", "uv.lock")):
            (to / name).parent.mkdir(parents=True, exist_ok=True)
            (to / name).write_text(git("show", f"{ref}:{name}"))


def check(scanner: Scanner, now: Path, before: Path | None, entries: Sequence[dict[str, Any]], today: date) -> bool:
    good = True
    for name, flaws in sorted(new_packages(scanner, now, before).items()):
        left = {f: s for f, s in flaws.items() if f not in accepted_now(entries, name, today)}
        if left:
            good = False
            print(f"FAIL  package {name}: {say(left)}")
    print(f"ok    {len(package_lists(now))} package lists read")
    if before is None:
        return good
    old = image_refs(before)
    fresh = sorted(image_refs(now) - old)
    for ref in fresh:
        repo, tag, _ = parts_of(ref)
        name = repo.rpartition("/")[2]
        try:
            stops, rest = new_image(scanner, ref, old)
        except (CheckError, OSError, subprocess.SubprocessError) as e:
            good = False
            print(f"FAIL  image {name} {tag} couldn't be checked: {e}")
            continue
        accepted = accepted_now(entries, name, today)
        stops = {f: s for f, s in stops.items() if f not in accepted}
        if stops:
            good = False
            print(f"FAIL  image {name} {tag}: {say(stops)}")
        else:
            print(f"ok    image {name} {tag}")
        if rest:
            print(f"      {len(rest)} serious flaws that we had already, or that no newer release fixes")
    if not fresh:
        print("ok    no container image changed")
    return good


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--osv", default="osv-scanner")
    parser.add_argument("--docker", default="docker")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--base", default="HEAD^1", help="the commit to compare with")
    which.add_argument("--all", action="store_true", help="every flaw in the package lists, new or not")
    args = parser.parse_args(argv)
    entries = load_accepted(ROOT / "config" / "accepted-flaws.yaml")
    with tempfile.TemporaryDirectory() as tmp:
        before = None
        if not args.all:
            before = Path(tmp)
            unpack(args.base, before)
        good = check(Scanner(args.osv, args.docker), ROOT, before, entries, datetime.now(UTC).date())
    if not good:
        print("\nTake a version without the flaw. If it can't matter here, Chris can accept it for up to 90 days\n"
              "in config/accepted-flaws.yaml (B237).")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
