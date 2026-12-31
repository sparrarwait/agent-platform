"""The model scout's runs, from the Mac's side (decisions B218 and B423).

launchd starts this at 10:00 on the 2nd of the month, and at boot in case one was
missed. It starts the agent's container for one run, so the agent takes no memory and holds no
certificate the rest of the time, then looks in the journal for what was due and builds the page of the map:

- `model-scout` is switched off in the registry (B165): nothing to do.
- This month's map and report are written: only build the page again.
- The kill switch is on, or something due wasn't written: look again in an hour.

"Again in an hour" is exit code 1, which launchd retries (model-scout.plist.j2).

The agent never touches the page. What it wrote came from a public site, so the page can send nothing
anywhere: its own rules (CSP) forbid every request, and allow only the script in it.

    python -m agent_platform.host.model_scout --registry ... --journal ... --killswitch ... \\
        --agents-dir ... --models ... --page ... --docker-compose ...
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from agent_platform.agents.model_scout.jobs import MAP, NAME, REPORT, RESEARCH, ROWS, SURVEY, finished, last_due
from agent_platform.appliance import killswitch
from agent_platform.host import architecture_scout, one_run, runs, scout_page
from agent_platform.host.scout_page import PageError
from agent_platform.identity import registry
from agent_platform.investment.daily import start_container
from agent_platform.journal import Event, Journal
from agent_platform.models import compare

SCOUT = f"spiffe://platform/agent/{NAME}"
TIMEOUT = 9000  # about 600 pages at three seconds each, and up to 106 read by the model
LEADS, MOST_LEADS = ("local", "training"), 10  # the AI scout's areas that are about models, and how many of its finds to show
TEMPLATE = Path(__file__).with_name("model_map.html")


def newest(journal: Journal) -> Event | None:
    written = [e for e in journal.events(kind=MAP) if e.actor == SCOUT]
    return written[-1] if written else None


def looked_into(journal: Journal) -> dict[str, Any] | None:
    """The newest research that Claude answered, for the page."""
    held = [e.payload for e in journal.events(kind=RESEARCH) if e.actor == SCOUT and e.payload["answer"]]
    if not held:
        return None
    r = held[-1]
    return {"made": scout_page.uk_date(r["run"]), **{k: r[k] for k in ("question", "answer", "unknown", "read", "sources")},
            "verdicts": [{"do": v["do"], "what": v["what"], "why": v["why"], "from": v["from"]} for v in r["verdicts"]]}


def lists(journal: Journal) -> dict[str, dict[str, Any]]:
    """Where the newest survey put each model, and why. Empty until there has been one."""
    events = [e.payload for e in journal.events(kind=SURVEY) if e.actor == SCOUT]
    return {m["n"]: m for e in events if e["run"] == events[-1]["run"] for m in e["models"]}


def tried(journal: Journal, models: Path) -> dict[str, str]:
    """Which models in the registry have been used or tested on the Mac, from its own scores and never from a page."""
    scored = {e.payload.get("model") for e in journal.events(kind=compare.KIND) if e.actor == compare.ACTOR}
    said = {"in use": "In use", "tried": "Tried"}
    return {m["id"]: said.get(m["status"], "Tried") for m in yaml.safe_load(models.read_text())["models"]
            if m["runs"] == "mac" and (m["status"] in said or m["weights"] in scored)}


def page(journal: Journal, event: Event, models: Path) -> str:
    run, held, placed = event.payload, tried(journal, models), lists(journal)
    rows = scout_page.rows(journal, SCOUT, ROWS, "models", run["run"])
    if len(rows) != run["count"]:
        raise PageError(f"{len(rows)} of {run['count']} models are in the journal")

    def label(row: dict[str, Any]) -> str:
        labels = {held[i] for i in row["reg"] if i in held}
        return "In use" if "In use" in labels else "Tried" if labels else ""

    return scout_page.fill(TEMPLATE, {
        "research": looked_into(journal), "leads": architecture_scout.about(journal, LEADS, MOST_LEADS),
        "machines": [{**m, "checked": m["checked"].isoformat()} for m in yaml.safe_load(models.read_text())["machines"]],
        "made": scout_page.uk_date(run["run"]), "first": run["first"], "problems": len(run["problems"]),
        "joined": run["joined"], "left": run["left"], "moved": run["moved"],
        "models": [{**{k: r[k] for k in ("n", "b", "g", "why", "ch", "fam", "lic", "at", "base", "seen", "cs", "sh", "ms", "arx", "reg")},
                    "tried": label(r), **({"on": {k: placed[r["n"]][k] for k in ("l", "why", "c", "e", "x")}} if r["n"] in placed else {})} for r in rows]})


def check(journal: Journal, engaged: Callable[[], bool], start: Callable[[], int], show: Callable[[Event], None],
          now: Callable[[], datetime] = lambda: datetime.now(UTC), *, listing: bool = False) -> tuple[int, str]:
    """Run whatever is due, and build the page. Returns the exit code and a line for the log."""
    def missing() -> list[str]:
        at = now()
        out = [] if one_run.written(journal, MAP, SCOUT, last_due(at)) else ["map"]
        report = one_run.written(journal, REPORT, SCOUT, last_due(at))
        return out if report and finished(report.payload, listing) else [*out, "report"]

    code = ""
    if missing():
        if engaged():
            return 1, "the kill switch is on, so nothing was started"
        code = one_run.outcome(start)
    late, event = missing(), newest(journal)
    if event:  # a map is worth showing even when the report failed
        try:
            show(event)
        except (OSError, PageError, KeyError, TypeError, ValueError) as exc:
            return 1, f"FAILED  the page couldn't be built: {type(exc).__name__}: {exc}"
    if late or not event:
        return 1, f"FAILED  no {' or '.join(late)} was written ({code})"
    done = f"{event.payload['count']} models on the map, {len(event.payload['moved'])} moved"
    return 0, f"{done}, and the page is built" if code else "nothing is due, so only the page was built again"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.model_scout", description=__doc__.splitlines()[0])
    for name in ("registry", "journal", "killswitch", "agents-dir", "models", "page"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--docker-compose", default="docker-compose")
    args = parser.parse_args(argv)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    if registry.load(args.registry).get(NAME) is None:
        print(f"{stamp} {NAME} is switched off, so nothing was read", flush=True)
        return 0
    settings = yaml.safe_load((args.agents_dir / "runtime/config/model-scout.yaml").read_text())
    with Journal(args.journal) as journal:
        code, line = check(journal, lambda: killswitch.is_engaged(args.killswitch),
                           lambda: start_container(args.docker_compose, args.agents_dir, NAME, TIMEOUT),
                           lambda event: scout_page.put(page(journal, event, args.models), args.page), listing=settings["survey"]["live"])
    print(f"{stamp} {line}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(runs.measured("model-scout", main))
