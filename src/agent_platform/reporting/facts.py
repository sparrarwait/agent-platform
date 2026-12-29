"""What the reporting app shows beside the journal (decisions B125, B127, B175, B176, B216 and B355).

Two halves, because they are known in different places:

- `from_checkout`: the agent register, the model registry, the strategy cards, the change log and
  the compliance register, read from the repository when the playbook runs, so they describe the commit the Mac is running.
- `daily`: how busy each host was and when each scheduled job last worked, one row a day, asked of
  Prometheus on the Mac each night. Summaries only, never raw series.

`send` puts both in one JSON file and adds it to the reporting bucket after the nightly journal
copy. The database replaces the first half and adds the second to the days it already holds.

    python -m agent_platform.reporting.facts checkout --root .    print the first half
    python -m agent_platform.reporting.facts send ...             what the launch daemon runs
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from agent_platform.backup.nightly import BackupError, Bucket
from agent_platform.host import runs
from agent_platform.identity import registry

BUCKET = "platform-reporting-feed"  # as in export.py, which needs DuckDB and this doesn't
PREFIX = "facts/"
PROMETHEUS = ("127.0.0.1", 9090)
DAYS = 14  # sent every night, so a missed night fills itself in; Prometheus keeps 30
CHANGES = 1000
STATUSES = ("testing", "paper", "live", "retiring")
KINDS = ("optimisation", "fix", "feature", "decision", "chore")

_CPU = '100 * (1 - avg(rate(node_cpu_seconds_total{{job="{0}", mode="idle"}}[5m])))'
# (host, what, unit, PromQL). The averages and peaks are over each whole UTC day.
MEASURES = (
    ("Mac", "CPU", "%", _CPU.format("mac")),
    ("Mac", "Memory", "%",
     '100 * (1 - sum(node_memory_free_bytes{job="mac"} + node_memory_inactive_bytes{job="mac"})'
     ' / sum(node_memory_total_bytes{job="mac"}))'),
    ("Mac", "Disk", "%", "100 * max(platform:mac_data_volume_used:ratio)"),
    ("Watchman", "CPU", "%", _CPU.format("watchman")),
    ("Watchman", "Memory", "%",
     '100 * (1 - sum(node_memory_MemAvailable_bytes{job="watchman"}) / sum(node_memory_MemTotal_bytes{job="watchman"}))'),
    ("Database", "CPU", "%", "100 * max(rate(platform_reporting_cpu_seconds[30m])) / max(platform_reporting_cpus)"),
    ("Database", "Storage", "GB", "max(platform_reporting_storage_bytes) / 1e9"),
    ("Claude", "Spend over 30 days", "$", "max(platform:claude_spend_usd:30d)"),
)
# Each leaves the time it last worked for Prometheus.
JOBS = (
    ("Journal backup", "platform_backup_last_success_timestamp_seconds"),
    ("Copy sent to the reporting database", "platform_reporting_push_last_success_timestamp_seconds"),
    ("Copy loaded by the reporting database", "platform_reporting_load_timestamp_seconds"),
    ("Share price fetch", "platform_prices_last_run_timestamp_seconds"),
    ("Strategy test saved a result", "platform_sweeps_last_result_timestamp_seconds"),
    ("Container image check", "platform_image_pins_checked_timestamp_seconds"),
)

Ask = Callable[[str, datetime, datetime], list[tuple[float, float]]]


class FactsError(Exception):
    """The facts could not be read, or would be misleading."""


# --- from the repository ----------------------------------------------------------------------


def agents(reg: registry.Registry) -> list[dict]:
    """The register: every real agent, then the ideas (B175)."""
    out = []
    for a in reg.agents.values():
        labels = [text for service, text in (("killswitch-engage", "Can engage the kill switch"),
                                             ("notes", "Can send Telegram notes")) if service in a.services]
        if a.broker:
            labels.append("Can reach the broker")
        out.append({
            "name": a.name, "area": a.area, "permission_level": a.permission_level,
            "permission": registry.LEVELS[a.permission_level], "status": "live" if a.live else "switched off",
            "description": a.description, "budget_usd": a.claude_budget_usd_month, "labels": ", ".join(labels),
        })
    out += [{
        "name": p.name, "area": p.area, "permission_level": p.permission_level,
        "permission": registry.LEVELS[p.permission_level], "status": "planned",
        "description": p.description, "budget_usd": None, "labels": "",
    } for p in reg.planned]
    return out


def models(root: Path, reg: registry.Registry) -> dict[str, list[dict]]:
    """The model registry, and which agents keep to B215 (B216). Scores come from the journal instead."""
    from agent_platform.models import catalogue, compare  # noqa: PLC0415 - as with PyYAML below

    held = catalogue.load(root / "config" / "models.yaml")
    catalogue.check_agents(held, reg)
    # A score only compares with others from the same questions, so the page says which are today's.
    questions = {t: compare.load_test(t, root / "config").sha256 for t in compare.TESTS}
    standing = {a.name: catalogue.standing(held, a) for a in reg.agents.values() if a.live}
    return {
        "models": [{**m, "checked": m["checked"].isoformat()} for m in held.models],
        "model_tests": [{**t, "questions": questions.get(t["id"])} for t in held.tests],
        "model_jobs": held.jobs,
        "model_agents": [{"agent": name, "standing": s, "why": why} for name, (s, why) in standing.items()],
    }


def compliance_page(root: Path) -> dict[str, list[dict]]:
    """The compliance register as the Compliance page shows it (B355)."""
    from agent_platform import compliance  # noqa: PLC0415 - it needs PyYAML too

    try:
        return compliance.page(root)
    except ValueError as exc:
        raise FactsError(str(exc)) from None


def decision_states(root: Path) -> dict[str, tuple[str, str]]:
    """Each decision's status in the log and its state in enforcement.yaml."""
    import yaml  # noqa: PLC0415 - only the checkout is read with PyYAML

    enforced = yaml.safe_load((root / "docs" / "decisions" / "enforcement.yaml").read_text())
    found = {}
    for line in (root / "DECISIONS.md").read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if re.fullmatch(r"B\d+", cells[0]) and len(cells) == 6:
            found[cells[0]] = (cells[4], str((enforced.get(cells[0]) or {}).get("state", "")))
    return found


def strategies(root: Path) -> list[dict]:
    """One card for each file in strategies/ (B127)."""
    import yaml  # noqa: PLC0415

    states = decision_states(root)
    out = []
    for path in sorted((root / "strategies").glob("*.md")):
        parts = path.read_text().split("---\n", 2)
        head = yaml.safe_load(parts[1]) if len(parts) == 3 and not parts[0] else None
        if not isinstance(head, dict) or set(head) != {"name", "status", "since", "scenarios", "changes"}:
            raise FactsError(f"{path.name}: needs front matter with name, status, since, scenarios and changes")
        if head["status"] not in STATUSES or not isinstance(head["since"], date) or not parts[2].strip():
            raise FactsError(f"{path.name}: needs a status from {STATUSES}, a date and a description")
        unknown = [d for d in head["changes"] if d not in states]
        if unknown:
            raise FactsError(f"{path.name}: no such decision: {unknown}")
        coming = [d for d in head["changes"]
                  if states[d][0] == "Proposed" or (states[d][0] == "Agreed" and states[d][1] == "planned")]
        out.append({
            "id": path.stem, "name": head["name"], "status": head["status"], "since": head["since"].isoformat(),
            "scenarios": ", ".join(head["scenarios"]), "changes_coming": ", ".join(coming),
            # One line for each paragraph: the files are wrapped for reading in an editor.
            "description": "\n\n".join(" ".join(p.split()) for p in parts[2].strip().split("\n\n")),
        })
    return out


def change(sha: str, at: str, message: str) -> dict:
    """One commit. A kind, metric and target count only if the pull request stated them (B126)."""
    title, _, body = message.strip().partition("\n")
    number = re.search(r" \(#(\d+)\)$", title)
    stated = {m[1].lower(): m[2].strip() for m in re.finditer(r"(?m)^(Kind|Metric|Target):[ \t]*(\S.*)$", body)}
    kind = stated.get("kind", "").lower()
    return {
        "sha": sha[:12], "at": at, "title": title[:number.start()] if number else title,
        "pull_request": int(number[1]) if number else None,
        "kind": kind if kind in KINDS else "not stated",
        "metric": stated.get("metric"), "target": stated.get("target"),
    }


def changes(root: Path) -> list[dict]:
    """What was merged, newest first, from git alone: no GitHub token is needed."""
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(root), "log", "--first-parent", f"--max-count={CHANGES}",  # noqa: S607
         "--date=format-local:%Y-%m-%dT%H:%M:%SZ", "--format=%H%x1f%cd%x1f%B%x1e"],
        capture_output=True, text=True, check=False, env={"TZ": "UTC", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"})
    if done.returncode:
        raise FactsError(f"git log failed: {done.stderr.strip()[:200]}")
    return [change(*entry.strip().split("\x1f", 2)) for entry in done.stdout.split("\x1e") if entry.strip()]


def from_checkout(root: Path) -> dict:
    log = changes(root)
    if not log:
        raise FactsError("the checkout has no commits")
    reg = registry.load(root / "config" / "agents.yaml")
    return {
        "commit": log[0]["sha"], "commit_at": log[0]["at"], "agents": agents(reg), **models(root, reg),
        "strategies": strategies(root), "changes": log, **compliance_page(root),
    }


# --- from Prometheus ----------------------------------------------------------------------------


def prometheus(query: str, start: datetime, end: datetime) -> list[tuple[float, float]]:
    """One value a day, as (time, value). An empty list means Prometheus holds nothing for it."""
    query = urllib.parse.urlencode({"query": query, "start": start.timestamp(), "end": end.timestamp(), "step": 86400})
    connection = http.client.HTTPConnection(*PROMETHEUS, timeout=60)
    try:
        connection.request("GET", f"/api/v1/query_range?{query}")
        answer = connection.getresponse()
        if answer.status != 200:
            raise FactsError(f"Prometheus refused a question ({answer.status})")
        series = json.loads(answer.read())["data"]["result"]
        return [(float(at), float(value)) for at, value in series[0]["values"]] if series else []
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError) as exc:
        raise FactsError(f"Prometheus could not be asked ({type(exc).__name__})") from None
    finally:
        connection.close()


def daily(ask: Ask, now: datetime) -> dict:
    """Whole UTC days only: a day that is still going would look quieter than it was."""
    midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    first = midnight - timedelta(days=DAYS - 1)

    def by_day(query: str) -> dict[str, float]:
        # The value at midnight describes the day that has just ended.
        return {(datetime.fromtimestamp(at, UTC) - timedelta(days=1)).date().isoformat(): value
                for at, value in ask(query, first, midnight) if math.isfinite(value)}

    use = []
    for host, what, unit, query in MEASURES:
        average, peak = by_day(f"avg_over_time(({query})[1d:5m])"), by_day(f"max_over_time(({query})[1d:5m])")
        use += [{"day": day, "host": host, "what": what, "unit": unit, "average": round(average[day], 3),
                 "peak": round(peak[day], 3)} for day in sorted(average.keys() & peak.keys())]
    jobs = []
    for job, metric in JOBS:
        for day, at in sorted(by_day(f"max(max_over_time({metric}[1d]))").items()):
            finished = datetime.fromtimestamp(at, UTC)
            # An older time means the job didn't work that day.
            jobs.append({"day": day, "job": job, "finished_at": finished.strftime("%Y-%m-%dT%H:%M:%SZ")
                         if finished.date().isoformat() == day else None})
    return {"utilisation": use, "jobs": jobs}


def send(checkout: Path, bucket: Bucket, now: datetime, ask: Ask = prometheus) -> str:
    """`checkout` is the first half, as the playbook leaves it."""
    facts = {"made_at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), **json.loads(checkout.read_text()), **daily(ask, now)}
    name = f"{PREFIX}{now:%Y%m%dT%H%M%SZ}.json"
    with tempfile.TemporaryDirectory(prefix="facts-") as tmp:
        file = Path(tmp) / "facts.json"
        file.write_text(json.dumps(facts, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        bucket.put(name, file)
    return name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.reporting.facts", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser("checkout")
    read.add_argument("--root", type=Path, required=True)
    nightly = commands.add_parser("send")
    nightly.add_argument("--checkout", type=Path, required=True, help="what `checkout` printed")
    nightly.add_argument("--oci-bin", type=Path, default=Path("/opt/homebrew/bin/oci"))
    nightly.add_argument("--oci-config", type=Path, default=Path.home() / ".oci" / "config")
    args = parser.parse_args(argv)

    if args.command == "checkout":
        try:
            print(json.dumps(from_checkout(args.root), indent=1, ensure_ascii=False))
        except (FactsError, registry.RegistryError, OSError) as exc:
            print(f"FAIL  {exc}", file=sys.stderr)
            return 1
        return 0

    os.umask(0o077)
    now = datetime.now(UTC)
    at = now.isoformat(timespec="seconds")
    try:
        name = send(args.checkout, Bucket(args.oci_bin, args.oci_config, bucket=BUCKET), now)
    except (FactsError, BackupError, OSError, ValueError) as exc:
        print(f"{at} FAIL  {exc}", file=sys.stderr)
        return 1
    print(f"{at} PASS  sent {name}")
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("reporting-facts", main))
