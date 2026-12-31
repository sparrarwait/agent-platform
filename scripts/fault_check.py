"""Do our tests notice when risky code is wrong? (decision B428)

For the lines a pull request adds or alters in the files named in config/fault-check.yaml, this makes
one small fault at a time in a copy of the repository and runs that part's tests on it. A fault that
no test notices points to a missing test. No model is used.

The faults: a comparison turned round (`<` for `>=`, `==` for `!=`, `in` for `not in`), `and` for `or`,
an `if` that never happens, a missing `not`, and `+` for `-` or `*` for `/`.

    python scripts/fault_check.py   # what the last commit, or GitHub's trial merge, changed
    python scripts/fault_check.py --all src/agent_platform/journal.py   # every line of these files
"""

from __future__ import annotations

import argparse
import ast
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = "config/fault-check.yaml"
OK = re.compile(r"# fault ok: *\S")
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.M)
WORKERS = 4
SWAPS: dict[type, type] = {
    ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
    ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.And: ast.Or, ast.Or: ast.And,
    ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
}


@dataclass(frozen=True)
class Fault:
    path: str
    line: int
    was: str
    now: str
    text: str  # the whole file, with the fault in it


def part_for(path: str, parts: list[dict]) -> dict | None:
    if not path.endswith(".py"):
        return None
    return next((p for p in parts if any(path == c or path.startswith(f"{c}/") for c in p["code"])), None)


def _other(node: ast.AST) -> list[tuple[ast.expr, str]]:
    """What to replace, and with what, for each fault this node can have."""
    if isinstance(node, ast.Compare):
        out: list[tuple[ast.expr, str]] = []
        for i, op in enumerate(node.ops):
            ops = [*node.ops[:i], SWAPS[type(op)](), *node.ops[i + 1:]]
            out.append((node, ast.unparse(ast.Compare(node.left, ops, node.comparators))))
        return out
    if isinstance(node, ast.BoolOp):
        return [(node, ast.unparse(ast.BoolOp(SWAPS[type(node.op)](), node.values)))]
    if isinstance(node, ast.BinOp) and type(node.op) in SWAPS:
        words = any(isinstance(side, ast.JoinedStr) or isinstance(side, ast.Constant) and isinstance(side.value, str | bytes)
                    for side in (node.left, node.right))
        return [] if words else [(node, ast.unparse(ast.BinOp(node.left, SWAPS[type(node.op)](), node.right)))]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return [(node, ast.unparse(node.operand))]
    if isinstance(node, ast.If | ast.IfExp):
        return [(node.test, "False")]
    return []


def faults(path: str, text: str, lines: set[int]) -> list[Fault]:
    """Every fault that starts on one of these lines, unless the line says why it makes no difference."""
    raw = text.encode()
    starts = [0]
    for one in raw.splitlines(keepends=True):
        starts.append(starts[-1] + len(one))
    rows, tree = text.splitlines(), ast.parse(text)
    skip = {id(n) for top in tree.body if isinstance(top, ast.If) and "__name__" in ast.unparse(top.test) for n in ast.walk(top)}
    out = []
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        for target, new in _other(node):
            if not lines & set(range(target.lineno, target.end_lineno + 1)):
                continue
            if any(OK.search(row) for row in rows[target.lineno - 1:target.end_lineno]):
                continue
            a = starts[target.lineno - 1] + target.col_offset
            b = starts[target.end_lineno - 1] + target.end_col_offset
            changed = (raw[:a] + f"({new})".encode() + raw[b:]).decode()
            out.append(Fault(path, target.lineno, " ".join(raw[a:b].decode().split()), new, changed))
    return out


def changed_lines(diff: str) -> dict[str, set[int]]:
    """The lines each file gained or had altered."""
    out = {}
    for one in re.split(r"^diff --git .*\n", diff, flags=re.M)[1:]:
        if name := re.search(r"^\+\+\+ b/(.+?)\t?$", one, re.M):
            out[name[1]] = {n for start, count in HUNK.findall(one) for n in range(int(start), int(start) + int(count or 1))}
    return out


class TestsFail(Exception):
    """A part's tests fail in the copy with no fault made, so they can't show anything."""


def copy(to: Path) -> Path:
    shutil.copytree(ROOT, to, symlinks=True, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".tools"))
    subprocess.run(["git", "init", "-q", str(to)], check=True)  # some tests ask git what it ignores
    return to


def passes(folder: Path, tests: list[str], limit: float) -> bool:
    """Whether the tests pass there. Running for too long counts as noticing the fault."""
    try:
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *(f"tests/{t}" for t in tests)],
            cwd=folder, capture_output=True, timeout=limit, check=False,
            env=os.environ | {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(folder / "src")}).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def try_all(found: list[Fault], parts: list[dict], seconds: float) -> tuple[list[Fault], int]:
    """The faults that no test noticed, and how many there was time to try."""
    if not found:
        return [], 0
    found = random.Random(1).sample(found, len(found))  # a fair pick of them, if time runs out
    until, missed, tried = time.monotonic() + seconds, [], []
    with tempfile.TemporaryDirectory() as tmp:
        folders: queue.Queue[Path] = queue.Queue()
        for i in range(WORKERS):
            folders.put(copy(Path(tmp) / str(i)))
        limits = {}
        for part in {p["name"]: p for f in found if (p := part_for(f.path, parts))}.values():
            began, folder = time.monotonic(), folders.get()
            if not passes(folder, part["tests"], 300):
                raise TestsFail(f"{part['name']}: its tests fail in a copy before any fault is made")
            limits[part["name"]] = 30 + 5 * (time.monotonic() - began)
            folders.put(folder)

        def one(fault: Fault) -> None:
            if time.monotonic() > until:
                return
            part, folder = part_for(fault.path, parts), folders.get()
            place = folder / fault.path
            whole = place.read_text()
            try:
                place.write_text(fault.text)
                if passes(folder, part["tests"], limits[part["name"]]):
                    missed.append(fault)
                tried.append(fault)
            finally:
                place.write_text(whole)
                folders.put(folder)

        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(one, found))
    return sorted(missed, key=lambda f: (f.path, f.line)), len(tried)


def report(missed: list[Fault], tried: int, total: int, blocks: bool) -> str:
    out = ["### Do the tests notice faults?", ""]
    if not total:
        return "\n".join([*out, "This change has no lines to try in the parts this check covers."])
    out.append(f"{tried - len(missed)} of {tried} small faults were noticed by the tests."
               + (f" There was no time for {total - tried} more." if tried < total else ""))
    if missed:
        out += ["", "No test noticed these. Add a test, or end the line with `# fault ok: <why>`."
                + ("" if blocks else " This is advice for now."), ""]
        out += [f"- `{f.path}:{f.line}`: `{f.was[:100]}` became `{f.now[:100]}`" for f in missed]
    return "\n".join(out)


def main(argv: list[str] | None = None, today: date | None = None) -> int:
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    args.add_argument("--all", nargs="+", metavar="FILE", help="every line of these files, as advice")
    given = args.parse_args(argv)
    config = yaml.safe_load((ROOT / CONFIG).read_text())
    parts = config["parts"]
    blocks = not given.all and (today or datetime.now(UTC).date()) >= config["blocks_from"]

    if given.all:
        changed = {path: set(range(1, len((ROOT / path).read_text().splitlines()) + 1)) for path in given.all}
    else:
        changed = changed_lines(subprocess.run(["git", "diff", "--no-renames", "-U0", "HEAD^1", "HEAD"],
                                               cwd=ROOT, check=True, capture_output=True, text=True).stdout)
    found = [f for path, lines in changed.items() if part_for(path, parts)
             for f in faults(path, (ROOT / path).read_text(), lines)]
    try:
        missed, tried = try_all(found, parts, config["seconds"])
    except TestsFail as why:
        print(f"::{'error' if blocks else 'warning'}::{why}")
        return 1 if blocks else 0
    words = report(missed, tried, len(found), blocks)
    print(words)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            out.write(words + "\n")
        for f in missed:
            print(f"::{'error' if blocks else 'warning'} file={f.path},line={f.line}::No test notices a fault here: "
                  f"{f.was[:100]} became {f.now[:100]}".replace("\n", " "))
    return 1 if missed and blocks else 0


if __name__ == "__main__":
    sys.exit(main())
