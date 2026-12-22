"""Ask the reporting database whether last night's copy arrived (decision B144).

The launch daemon runs this every hour as the platform account:

1. Read the read-only login from Vault with the Mac's own OCI identity. It is held in memory
   for this run only, never in a file.
2. Sign in through the watchman's proxy and read one view, `reporting.load_status`.
3. Leave the time of the newest load for Prometheus, which alerts when it grows old.

The login can read that view and change nothing (infra/oci/reporting/reader.sql). Signing in
also restarts the 7-day idle clock that stops a free database.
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

from agent_platform.host import textfile
from agent_platform.secrets import fetch

PROXY = "http://watchman:3129"
QUERY = "SELECT status, events, last_seq, loaded_at_epoch FROM reporting.load_status"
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


def ask(host: str, password: str) -> bytes:
    """Run QUERY as the read-only login."""
    token = base64.b64encode(f"REPORTING_READER:{password}".encode()).decode()
    request = urllib.request.Request(  # noqa: S310 - always https, to a checked Oracle host
        f"https://{host}/ords/reader/_/sql", data=QUERY.encode(),
        headers={"Content-Type": "application/sql", "Authorization": f"Basic {token}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": PROXY}))
    try:
        with opener.open(request, timeout=60) as answer:
            return answer.read(1_000_000)
    except urllib.error.HTTPError as exc:
        raise CheckError(f"the database answered HTTP {exc.code}") from None
    except OSError as exc:
        raise CheckError(f"the database could not be reached ({type(exc).__name__})") from None


def loaded_at(answer: bytes) -> tuple[int, int]:
    """When the newest copy was loaded, and how many events are held."""
    try:
        (item,) = json.loads(answer)["items"]
        if "resultSet" not in item:
            raise CheckError(f"the database refused the query: {str(item.get('errorDetails'))[:200]}")
        (row,) = item["resultSet"]["items"]
        if row["status"] != "ready":
            raise CheckError("the database holds no complete copy yet")
        return int(row["loaded_at_epoch"]), int(row["events"])
    except (ValueError, KeyError, TypeError):
        raise CheckError("unexpected answer from the database") from None


def main(argv: list[str] | None = None, runner: fetch.Runner = fetch.run_command,
         asker: Callable[[str, str], bytes] = ask) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.reporting.check", description=__doc__.splitlines()[0])
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    at = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        secret = fetch.fetch_secret(fetch.REPORTING_READER, fetch.load_settings(args.settings), runner)
        when, events = loaded_at(asker(*login(secret)))
        textfile.write(args.textfile_dir, "reporting_load.prom", [
            textfile.Gauge("platform_reporting_load_timestamp_seconds",
                           "When the reporting database loaded its newest copy.", when),
            textfile.Gauge("platform_reporting_events", "Journal events the reporting database holds.", events),
        ])
    except (CheckError, fetch.SecretError, OSError, ValueError) as exc:
        print(f"{at} FAIL  {exc}", file=sys.stderr)
        return 1
    print(f"{at} PASS  {events} events, loaded {datetime.fromtimestamp(when, UTC).isoformat()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
