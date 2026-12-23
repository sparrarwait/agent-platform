"""The architecture scout's monthly run, from the Mac's side (decisions B210 and B212).

launchd starts this at 10:00 on the 1st, and at boot in case that was missed. It starts the agent's
container for one run, then looks in the journal for this month's report and builds the page Chris
reads from it:

- `architecture-scout` is switched off in the registry (B165): nothing to do.
- The report is written: only build the page again, in case an install changed how it looks.
- The kill switch is on, or the run wrote no report: look again in an hour.

"Again in an hour" is exit code 1, which launchd retries (architecture-scout.plist.j2).

The agent never touches the page. What it wrote came from other people's sites, so the page can
send nothing anywhere: its own rules (CSP) forbid every request, and allow only the script in it.

    python -m agent_platform.host.architecture_scout --registry ... --journal ... --killswitch ... \\
        --agents-dir ... --config ... --page ... --docker-compose ...
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform.agents.architecture_scout import people
from agent_platform.agents.architecture_scout.jobs import NAME, PEOPLE, REPORT, WORKS, Config, last_due, load_config
from agent_platform.appliance import killswitch
from agent_platform.identity import registry
from agent_platform.investment.daily import start_container
from agent_platform.journal import Event, Journal

SCOUT = f"spiffe://platform/agent/{NAME}"
TIMEOUT = 10_800  # about 400 pages at three seconds each, and 60 things read one at a time
TEMPLATE = Path(__file__).with_name("field_map.html")
KINDS = {people.CIRCLE: "AI Engineer or Latent Space", people.CITED: "cited by people on the map",
         people.REVIEWED: "a paper at a conference where experts review the work", people.OWN: "their own blog"}
UK = ZoneInfo("Europe/London")


class PageError(Exception):
    """The journal's pieces don't make a whole map."""


def newest(journal: Journal) -> Event | None:
    written = [e for e in journal.events(kind=REPORT) if e.actor == SCOUT]
    return written[-1] if written else None


def _pieces(journal: Journal, kind: str, name: str, run: str) -> list[dict[str, Any]]:
    return [row for e in journal.events(kind=kind) if e.actor == SCOUT and e.payload.get("run") == run for row in e.payload[name]]


def _safe(url: str) -> str:
    """Every link on the page comes through here. Anything that isn't a plain https address is left out."""
    return url if re.fullmatch(r"https://[A-Za-z0-9.-]+(?:/[^\s\"'<>\\]*)?", url) else "https://openalex.org/"


def page(journal: Journal, report: Event, config: Config) -> str:
    r = report.payload
    made = datetime.fromisoformat(r["run"]).astimezone(UK).date()
    held, works = _pieces(journal, PEOPLE, "people", r["run"]), _pieces(journal, WORKS, "works", r["run"])
    if (len(held), len(works)) != (r["people"], r["works"]):
        raise PageError(f"{len(held)} of {r['people']} people and {len(works)} of {r['works']} works are in the journal")
    data = {
        "made": made.isoformat(), "quiet": people.QUIET.days, "weights": people.WEIGHTS, "kinds": KINDS, "most_new": config.most_new_people,
        "areas": {a: p.name for a, p in config.parts.items()},
        "ours": {a: [p.ours, list(p.decisions), p.what.rstrip(".")] for a, p in config.parts.items()},
        "people": [{"n": p["n"], "o": p["o"], "a": p["a"], "s": p["s"], "w": p["w"], "d": p["d"], "sc": p["sc"], "cb": p["c"], "new": p["new"],
                    "age": (made - date.fromisoformat(p["d"])).days, "eng": int(not p["i"]),
                    "pt": {k.capitalize(): v for k, v in p["pt"].items()}} for p in held],
        "works": [{**w, "u": _safe(w["u"])} for w in works],
        "recs": [{**s, "url": _safe(s["url"])} for s in r["suggestions"]],
        **{k: r[k] for k in ("read", "notes", "joined", "left", "first", "check")}, "problems": len(r["problems"]),
    }
    # "<" is the only way out of a script block.
    embedded = json.dumps(data, ensure_ascii=True).replace("<", "\\u003c")
    template = TEMPLATE.read_text()
    script = template.partition("<script>")[2].partition("</script>")[0]  # our own file, with one such tag
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    csp = f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
    return template.replace("__CSP__", csp).replace("__DATA__", embedded)


def put(text: str, path: Path) -> None:
    """All of the page or none of it, readable by the people with an account on the Mac.

    On macOS a new file takes its folder's group, and the playbook gave the folder to everyone's: staff.
    """
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".field-map-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise


def check(journal: Journal, engaged: Callable[[], bool], start: Callable[[], int], show: Callable[[Event], None],
          now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> tuple[int, str]:
    """Run this month's look if it is due, and build the page. Returns the exit code and a line for the log."""
    def this_months() -> Event | None:
        event = newest(journal)
        return event if event and datetime.fromisoformat(event.at) >= last_due(now()) else None

    code = ""
    if not (event := this_months()):
        if engaged():
            return 1, "the kill switch is on, so nothing was started"
        try:
            code = f"exit code {start()}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            code = type(exc).__name__
        event = this_months()
    if not event:
        return 1, f"FAILED  no report was written ({code})"
    try:
        show(event)
    except (OSError, PageError, KeyError, TypeError, ValueError) as exc:
        return 1, f"FAILED  the page couldn't be built: {type(exc).__name__}: {exc}"
    r = event.payload
    done = f"{r['people']} people, {r['read']} things read, {len(r['suggestions'])} suggestions, {len(r['problems'])} problems"
    return 0, f"{done}, and the page is built" if code else "already done this month, so only the page was built again"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.architecture_scout", description=__doc__.splitlines()[0])
    for name in ("registry", "journal", "killswitch", "agents-dir", "config", "page"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--docker-compose", default="docker-compose")
    args = parser.parse_args(argv)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    if registry.load(args.registry).get(NAME) is None:
        print(f"{stamp} {NAME} is switched off, so nothing was read", flush=True)
        return 0
    config = load_config(args.config)
    with Journal(args.journal) as journal:
        code, line = check(journal, lambda: killswitch.is_engaged(args.killswitch),
                           lambda: start_container(args.docker_compose, args.agents_dir, NAME, TIMEOUT),
                           lambda event: put(page(journal, event, config), args.page))
    print(f"{stamp} {line}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
