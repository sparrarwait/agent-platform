"""Ask the reporting database whether last night's copy arrived and how busy it is (B144, B145).

The launch daemon runs this every 5 minutes as the platform account:

1. Read the read-only login from Vault with the Mac's own OCI identity. It is held in memory
   for this run only, never in a file.
2. Sign in through the watchman's proxy and read three views, `reporting.load_status`,
   `reporting.database_use` and `reporting.sweep_status` (B135).
3. Leave the answers for Prometheus, which works out the CPU average and alerts when the
   newest load, or the newest reading, grows old.

The login can read those views and change nothing (infra/oci/reporting/). Signing in also
restarts the 7-day idle clock that stops a free database.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from agent_platform import maintenance
from agent_platform.host import runs, textfile
from agent_platform.secrets import fetch

PROXY = "http://watchman:3129"
QUERIES = """SELECT status, events, loaded_at_epoch FROM reporting.load_status;
SELECT cpu_seconds, cpus, storage_bytes FROM reporting.database_use;
SELECT pieces_left, passing, variants_tried, last_result_epoch FROM reporting.sweep_status;"""
HOST = re.compile(r"[A-Za-z0-9.-]+\.oraclecloudapps\.com")
PASSWORD = re.compile(r"[A-Za-z0-9]{12,30}")


class CheckError(Exception):
    """The database could not be asked, or its copy is not complete. Never holds a secret."""


def login(value: bytes) -> tuple[str, str]:
    """The secret's host and password, checked, so the password only ever goes to Oracle."""
    try:
        data = json.loads(value)
        host, password = data["host"], data["password"]
        if set(data) == {"host", "password"} and HOST.fullmatch(host) and PASSWORD.fullmatch(password):
            return host, password
    except (ValueError, KeyError, TypeError):
        pass
    raise CheckError(f"{fetch.REPORTING_READER} must hold exactly the database's host and password")


def ask(host: str, password: str, queries: str = QUERIES) -> bytes:
    """Run QUERIES, or the paper portfolios' own (B190), as the read-only login."""
    token = base64.b64encode(f"REPORTING_READER:{password}".encode()).decode()
    request = urllib.request.Request(  # noqa: S310 - always https, to a checked Oracle host
        f"https://{host}/ords/reader/_/sql", data=queries.encode(),
        headers={"Content-Type": "application/sql", "Authorization": f"Basic {token}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": PROXY}))
    try:
        with opener.open(request, timeout=60) as answer:
            return answer.read(1_000_000)
    except urllib.error.HTTPError as exc:
        raise CheckError(f"the database answered HTTP {exc.code}") from None
    except OSError as exc:
        raise CheckError(f"the database could not be reached ({type(exc).__name__})") from None


def rows(answer: bytes) -> list[dict | str]:
    """One item per query: its row, or Oracle's reason for refusing it."""
    try:
        items = json.loads(answer)["items"]
        found = [i["resultSet"]["items"][0] if "resultSet" in i else f"refused: {str(i.get('errorDetails'))[:200]}"
                 for i in items]
    except (ValueError, KeyError, TypeError, IndexError):
        raise CheckError("unexpected answer from the database") from None
    if len(found) != 3:
        raise CheckError("unexpected answer from the database")
    return found


def load_gauges(row: dict | str) -> list[textfile.Gauge]:
    if isinstance(row, str) or row.get("status") != "ready":
        raise CheckError(f"load: {row if isinstance(row, str) else 'the database holds no complete copy yet'}")
    return [
        textfile.Gauge("platform_reporting_load_timestamp_seconds",
                       "When the reporting database loaded its newest copy.", int(row["loaded_at_epoch"])),
        textfile.Gauge("platform_reporting_events", "Journal events the reporting database holds.", int(row["events"])),
    ]


def use_gauges(row: dict | str, now: float) -> list[textfile.Gauge]:
    if isinstance(row, str):
        raise CheckError(f"use: {row}")
    return [
        textfile.Gauge("platform_reporting_use_timestamp_seconds", "When the database's use was last read.", now),
        textfile.Gauge("platform_reporting_cpu_seconds", "CPU used since the database started.",
                       float(row["cpu_seconds"])),
        textfile.Gauge("platform_reporting_cpus", "CPUs the database may use.", int(row["cpus"])),
        textfile.Gauge("platform_reporting_storage_bytes", "Storage the database takes, of 20 GB.",
                       int(row["storage_bytes"])),
    ]


def sweep_gauges(row: dict | str, now: float) -> list[textfile.Gauge]:
    if isinstance(row, str):
        raise CheckError(f"sweeps: {row}")
    return [
        textfile.Gauge("platform_sweeps_read_timestamp_seconds", "When the sweeps' progress was last read.", now),
        textfile.Gauge("platform_sweeps_pieces_left", "Pieces of the current questions still to run.",
                       int(row["pieces_left"])),
        textfile.Gauge("platform_sweeps_passing", "Variants that beat luck on the newest prices.", int(row["passing"])),
        textfile.Gauge("platform_sweeps_variants_tried", "Different variants ever tried.", int(row["variants_tried"])),
        textfile.Gauge("platform_sweeps_last_result_timestamp_seconds", "When a sweep last saved a result, or 0.",
                       int(row["last_result_epoch"])),
    ]


def main(argv: list[str] | None = None, runner: fetch.Runner = fetch.run_command,
         asker: Callable[[str, str], bytes] = ask) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.reporting.check", description=__doc__.splitlines()[0])
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, required=True)
    parser.add_argument("--calendar", action="store_true", help="wait while the maintenance calendar says so (B306)")
    args = parser.parse_args(argv)

    now = datetime.now(UTC)
    if why := maintenance.held(maintenance.CALENDAR if args.calendar else None, ("watchman", "database"), now):
        print(f"{now.isoformat(timespec='seconds')} HELD  {why}")
        return 0
    problems = []
    try:
        secret = fetch.fetch_secret(fetch.REPORTING_READER, fetch.load_settings(args.settings), runner)
        load, use, sweeps = rows(asker(*login(secret)))
        # Each stands alone, so one that fails doesn't hide the other.
        for name, gauges in (("load", lambda: load_gauges(load)), ("use", lambda: use_gauges(use, now.timestamp())),
                             ("sweeps", lambda: sweep_gauges(sweeps, now.timestamp()))):
            try:
                textfile.write(args.textfile_dir, f"reporting_{name}.prom", gauges())
            except (KeyError, TypeError, ValueError):
                problems.append(f"{name}: unexpected answer from the database")
            except CheckError as exc:
                problems.append(str(exc))
    except (CheckError, fetch.SecretError, OSError, ValueError) as exc:
        problems.append(str(exc))
    at = now.isoformat(timespec="seconds")
    for problem in problems:
        print(f"{at} FAIL  {problem}", file=sys.stderr)
    if not problems:
        print(f"{at} PASS  read the load, the database's use and the sweeps")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(runs.measured("reporting-check", main))
