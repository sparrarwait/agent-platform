"""The strategy sweeps, run on the watchman's spare Arm cores (decision B401).

The watchman holds no code but this file and backtest.py, both built into it. It does two separate
jobs, as two services, so that the one that tests has no network at all:

    sync   fetch the newest prices and questions from the feed bucket, and send finished pieces
    run    test them, with the Python rules, for as long as it is given

A piece is one question's variants on one history, as in the database. Each finished piece is one
small file, which the database reads and checks before it counts.

    python3 -I watchman_sweeps.py sync --folder /var/lib/sweeps
    python3 -I watchman_sweeps.py run --folder /var/lib/sweeps --minutes 55
"""

from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import astuple
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I leaves the script's folder out

try:
    from agent_platform.investment import backtest
except ImportError:  # on the watchman the two files sit side by side
    import backtest  # type: ignore[import-not-found,no-redef]

MARKET = "SPY"
FIRST_TEST = date(2015, 1, 1)  # as c_first_test in sweeps.sql
SHUFFLES = 100
FEED, RESULTS = "platform-reporting-feed", "platform-sweeps"
PRICES = re.compile(r"prices/\d{8}T\d{6}Z-rows\d+\.parquet")
QUESTIONS = re.compile(r"questions/\d{8}T\d{6}Z\.json")
OCI = "/opt/oci-cli/bin/oci"

Oci = Callable[..., str]


def oci(*args: str) -> str:
    return subprocess.run([OCI, "--auth", "instance_principal", "os", *args],  # noqa: S603 - fixed program
                          check=True, capture_output=True, text=True, timeout=600).stdout


def newest(prefix: str, pattern: re.Pattern, cli: Oci) -> str | None:
    listed = json.loads(cli("object", "list", "-bn", FEED, "--prefix", prefix, "--all") or "{}")
    names = [o["name"] for o in listed.get("data", []) if pattern.fullmatch(o["name"])]
    return max(names, default=None)


def sync(folder: Path, cli: Oci = oci) -> None:
    """Fetch what is new, then send what is finished. A file that was sent is not sent again."""
    inbox, out, sent = folder / "in", folder / "out", folder / "sent"
    for part in (inbox, out, sent):
        part.mkdir(parents=True, exist_ok=True)
    for prefix, pattern, local in (("prices/", PRICES, "prices"), ("questions/", QUESTIONS, "questions")):
        name = newest(prefix, pattern, cli)
        note = inbox / f"{local}.name"
        if name is None or (note.exists() and note.read_text() == name):
            continue
        part = inbox / f"{local}.part"
        cli("object", "get", "-bn", FEED, "--name", name, "--file", str(part))
        part.replace(inbox / local)
        note.write_text(name)
    for file in sorted(out.glob("*/*.json")):
        mark = sent / f"{file.parent.name}--{file.stem}"
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        if mark.exists() and mark.read_text() == digest:
            continue
        cli("object", "put", "-bn", RESULTS, "--name", f"results/{file.parent.name}/{file.name}",
            "--file", str(file), "--force")
        mark.write_text(digest)  # the file stays: it says which variants are done


def rows(parquet: Path) -> tuple[Iterator, int]:
    """The price file as backtest.py takes it, and the day testing starts, as read_prices does."""
    import duckdb

    db = duckdb.connect(config={"memory_limit": "2GB", "threads": 1, "autoinstall_known_extensions": False,
                                "autoload_known_extensions": False})
    db.execute("CREATE TABLE p AS SELECT ticker, day, open, low, close, volume, adj_close FROM read_parquet(?)",
               [str(parquet)])
    db.execute(f"CREATE TABLE days AS SELECT day, row_number() OVER (ORDER BY day) AS n FROM p WHERE ticker = '{MARKET}'")
    start = db.execute("SELECT count(*) + 1 FROM days WHERE day < ?", [FIRST_TEST]).fetchone()[0]
    length = db.execute("SELECT count(*) FROM days").fetchone()[0]
    if start <= backtest.YEAR or length < start + backtest.YEAR:
        raise SystemExit(f"the market history is too short: {length} days")
    found = db.execute(f"""
        SELECT 0, d.n, p.open, p.low, p.close, p.volume, p.adj_close FROM p JOIN days d ON d.day = p.day
         WHERE p.ticker = '{MARKET}'
        UNION ALL
        SELECT dense_rank() OVER (ORDER BY p.ticker), d.n, p.open, p.low, p.close, p.volume, p.adj_close
          FROM p JOIN days d ON d.day = p.day WHERE p.ticker != '{MARKET}'
        ORDER BY 1, 2""")  # noqa: S608 - no value in it comes from outside

    def each() -> Iterator:
        while batch := found.fetchmany(5000):
            for row in batch:
                yield backtest.Day(*row)

    return each(), start


def done(folder: Path, prices_name: str, question: str, history: int) -> set[tuple]:
    """The variants of one piece that already have a result."""
    file = folder / "out" / prices_name / f"{question}-{history}.json"
    return {tuple(r[:10]) for r in json.loads(file.read_text())["results"]} if file.exists() else set()


def waiting(folder: Path, prices_name: str, questions: list[dict]) -> list[tuple[str, int, list[tuple]]]:
    """What is left, in the questions' order and then by history."""
    found = []
    for question in questions:
        for history in range(SHUFFLES + 1):
            have = done(folder, prices_name, question["id"], history)
            left = [v for v in map(tuple, question["variants"]) if v not in have]
            if left:
                found.append((question["id"], history, left))
    return found


_prices = None  # shared with the workers by fork


def piece(folder: Path, prices_file: str, question: str, history: int, variants: list[tuple]) -> str:
    tested = backtest.History(_prices, history)
    results = [[*v, *astuple(tested.test(backtest.Settings(*v)))] for v in variants]
    stem = Path(prices_file).name.removesuffix(".parquet")
    target = folder / "out" / stem / f"{question}-{history}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    held = json.loads(target.read_text())["results"] if target.exists() else []
    body = {"prices": Path(prices_file).name, "question": question, "history": history, "results": held + results}
    if history == 0:
        body["market"] = list(astuple(tested.hold_market()))
    part = target.with_suffix(".part")
    part.write_text(json.dumps(body, separators=(",", ":")))
    part.replace(target)
    return f"{question} {history}: {len(results)}"


def run(folder: Path, minutes: float, workers: int = 2) -> int:
    """Test pieces until none are left or the time is up. Returns how many were finished."""
    global _prices
    stop = time.monotonic() + minutes * 60
    inbox = folder / "in"
    try:
        prices_file = (inbox / "prices.name").read_text()
        questions = json.loads((inbox / "questions").read_text())
    except OSError:
        return 0  # nothing has arrived yet
    todo = waiting(folder, Path(prices_file).name.removesuffix(".parquet"), questions)
    if not todo:
        return 0
    found, start = rows(inbox / "prices")
    _prices = backtest.Prices(found, start)
    finished = 0
    with multiprocessing.get_context("fork").Pool(workers) as pool:
        while todo and time.monotonic() < stop:
            batch, todo = todo[:workers], todo[workers:]
            for said in pool.starmap(piece, [(folder, prices_file, *one) for one in batch]):
                print(said)
                finished += 1
    return finished


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="watchman_sweeps", description=__doc__.splitlines()[0])
    parser.add_argument("job", choices=["sync", "run"])
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--minutes", type=float, default=55)
    args = parser.parse_args(argv)
    os.umask(0o027)
    if args.job == "sync":
        sync(args.folder)
    else:
        print(f"finished {run(args.folder, args.minutes)} pieces")
    return 0


if __name__ == "__main__":
    sys.exit(main())
