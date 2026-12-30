"""What the ops agent looks at (B103, B116, B117).

Every query is written here and reviewed; the model never writes one. Each function returns one
dated block, short by construction, and says how much it left out.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model import Block

MAX_LOG_LINES = 25
MAX_LINE = 160
MAX_ROWS = 25
MAX_KINDS = 12  # of error in the digest
MAX_REPEATED = 5  # kinds listed in the digest's opening
REPEATED = 3  # times in a day
LOG_PAGE, MOST_PAGES = 500, 20  # lines per question to Loki, and questions per digest
NO_DATA = ": no data"

# Alloy names each stream by the file inside its container (config.alloy).
LOGS = "/host/log"
ERRORS = r'|~ "(?i)(error|fail|refus|denied|traceback|exception|killed)"'
# What agents write to the journal is in platformd's log too. Reading it back would let a note feed
# on itself, and would put an article's words, from an agent that reads the web, into this prompt (B166).
# The nightly lock test's refusals are expected, and the Mac's own job says if one is missing (B188).
NOT_OURS = r'!~ "\"agent\": \"|\"caller\": \"chaos\""'
# What that test added to the gateway's count in the last day, or nothing.
LOCK_TEST = ("(max(platform_chaos_gateway_refusals and on() "
             "(time() - max(platform_chaos_last_run_timestamp_seconds) < 86400)) or vector(0))")
LOG_FOR_ALERT = {
    "BackupMissed": "backup.log",
    "CertificatesNotRotating": "issuer.log",
    "ReportingPushMissed": "reporting-export.log",
    "WatchmanSilent": "heartbeat.log",
}


# Batch jobs that fetch prices and copy results. They use the platform and can't take part of it
# down, but their errors sat beside these alerts and the local model blamed them for both (B264).
BATCH_LOGS = ("investment-check", "paper", "practice-orders", "prices", "reporting-check", "reporting-export",
              "reporting-facts")
BATCH_CANT_CAUSE = frozenset({"ScrapeTargetDown", "WatchmanSilent"})


def _percent(v: float) -> str:
    return f"{v:.0%}"


def _dollars(v: float) -> str:
    return f"${v:.2f}"


def _hours(v: float) -> str:
    # "0.0 hours" read as "silent" to the local model; minutes are plain.
    return f"{v / 60:.0f} minutes" if v < 5400 else f"{v / 3600:.1f} hours"


def _days(v: float) -> str:
    return f"{v / 86400:.0f} days"


def _number(v: float) -> str:
    return f"{v:.0f}"


def _gigabytes(v: float) -> str:
    return f"{v / 1e9:.1f} GB"


def _counted(metric: str, days: int, ago: int = 0) -> str:
    """How much a LiteLLM counter grew. increase() misses what a series already held when it first
    appeared, which is its first call, so that is added (as in rules/platform.yml)."""
    span = f"{metric}[{days}d]" + (f" offset {ago}d" if ago else "")
    first = f"min_over_time({span})"
    return (f"sum(increase({span}) + (({first} unless last_over_time({metric}[1h] offset {days + ago}d)) "
            f"or 0 * {first}))")


class Looked:
    """Reads for one alert, and keeps what came back, so the run can become a test case (B173).

    Lines are kept as cut for the prompt, never whole: the journal can't be edited afterwards.
    """

    MOST_BYTES = 16_000  # half of what platformd and the reporting copy take

    def __init__(self, appliance: Appliance) -> None:
        self.appliance = appliance
        self.values: dict[str, float | None] = {}
        self.lines: list[list[str]] = []
        self.unread: list[str] = []

    def metrics(self, promql: str, at: datetime) -> list[tuple[dict[str, str], float]]:
        try:
            result = self.appliance.metrics(promql, at)
        except ApplianceError:
            self.unread.append("metrics")
            raise
        self.values[promql] = result[0][1] if result else None
        return result

    def logs(self, logql: str, start: datetime, end: datetime, limit: int) -> list[tuple[datetime, str]]:
        name = re.search(rf'filename="{LOGS}/([^"]+)"', logql)
        try:
            lines = self.appliance.logs(logql, start, end, limit)
        except ApplianceError:
            self.unread.append("logs")
            raise
        self.lines += [[at.isoformat(timespec="seconds"), name[1] if name else "", line.strip()[:MAX_LINE]]
                       for at, line in lines[-MAX_LOG_LINES:]]
        return lines

    def payload(self, alert: dict[str, Any], occurrence: str, now: datetime,
                earlier: list[dict[str, Any]]) -> dict[str, Any]:
        labels = {q: label for label, q, _ in HEALTH}
        notes = alert.get("annotations", {})
        found: dict[str, Any] = {
            "alert": alert["labels"]["alertname"], "occurrence": occurrence, "looked": now.isoformat(timespec="seconds"),
            "since": alert["startsAt"], "tier": alert["labels"].get("tier", ""),
            "labels": {k: str(v)[:60] for k, v in alert["labels"].items() if k not in ("alertname", "tier", "decision")},
            "summary": str(notes.get("summary", ""))[:200], "description": str(notes.get("description", ""))[:800],
            "metrics": {labels.get(q, q): v for q, v in self.values.items()},
            "earlier": [{"at": e["at"], "probably": str(e["payload"].get("probably", ""))} for e in earlier],
            "unread": self.unread, "logs": sorted(self.lines), "left_out": 0}
        while found["logs"] and len(json.dumps(found, ensure_ascii=False).encode()) > self.MOST_BYTES:
            found["logs"].pop(0)
            found["left_out"] += 1
        return found


Row = tuple[str, str, Callable[[float], str]]

HEALTH: tuple[Row, ...] = (
    ("Mac disk used", "platform:mac_data_volume_used:ratio", _percent),
    ("Mac swap used", 'sum(node_memory_swap_used_bytes{job="mac"})', _gigabytes),
    ("Scrape targets down now", "count(up == 0) or vector(0)", _number),
    ("Claude spend, last 24 hours", _counted("litellm_spend_metric_total", 1), _dollars),
    ("Claude spend, last 30 days (cap $5)", "platform:claude_spend_usd:30d", _dollars),
    ("Model requests, last 24 hours", _counted("litellm_requests_metric_total", 1), _number),
    ("Requests the gateway refused, last 24 hours", 
     f"clamp_min(sum(increase(envoy_http_ext_authz_denied[24h])) - {LOCK_TEST}, 0)", _number),
    ("Time since the last journal backup", "time() - max(platform_backup_last_success_timestamp_seconds)", _hours),
    ("Time since the last reporting copy", "time() - max(platform_reporting_push_last_success_timestamp_seconds)", _hours),
    ("Time since the watchman last answered (under 5 minutes is normal)", "time() - max(platform_heartbeat_last_success_timestamp_seconds)", _hours),
    ("Age of the gateway's certificate",
     'time() - max(platform_certificate_newest_issued_timestamp_seconds{kind="appliance"})', _hours),
    ("Days until the next credential expires", "min(platform:credential_expires:timestamp_seconds) - time()", _days),
)

WEEK: tuple[Row, ...] = (
    ("Disk used now", "platform:mac_data_volume_used:ratio", _percent),
    ("Disk used a week ago", "platform:mac_data_volume_used:ratio offset 7d", _percent),
    ("Claude spend, last 7 days", _counted("litellm_spend_metric_total", 7), _dollars),
    ("Claude spend, the 7 days before", _counted("litellm_spend_metric_total", 7, ago=7), _dollars),
    ("Longest the gateway's certificate went without renewal (20 to 30 minutes is normal, 60 is too long)",
     'max_over_time((time() - max(platform_certificate_newest_issued_timestamp_seconds{kind="appliance"}))[7d:5m])', _hours),
    ("Most swap used at once", 'max_over_time(sum(node_memory_swap_used_bytes{job="mac"})[7d:5m])', _gigabytes),
    ("Containers not running their pinned image", "sum(platform_image_pin_mismatch)", _number),
    ("Time since images were last checked", "time() - max(platform_image_pins_checked_timestamp_seconds)", _hours),
)


def table(appliance: Appliance | Looked, source: str, rows: tuple[Row, ...], now: datetime) -> Block:
    lines = []
    for label, query, show in rows:
        result = appliance.metrics(query, now)
        # Missing isn't zero: say so, or a dead exporter reads as good news.
        lines.append(f"- {label}" + (f": {show(result[0][1])}" if result else NO_DATA))
    return Block(source, now, "\n".join(lines))


def _rows(lines: list[str], none: str) -> str:
    shown = lines[:MAX_ROWS]
    if len(lines) > MAX_ROWS:
        shown.append(f"[{len(lines) - MAX_ROWS} more left out]")
    return "\n".join(shown) or none


Fired = tuple[str, str, float]  # alert name, tier, minutes


def last_day(appliance: Appliance, now: datetime) -> list[Fired]:
    """Every alert that fired in the last day, urgent first. The Watchdog has its own tier."""
    result = appliance.metrics(
        'sum by (alertname, tier) (count_over_time(ALERTS{alertstate="firing", tier=~"urgent|digest"}[24h])) / 2', now)
    return [(m.get("alertname", "?"), m.get("tier", "?"), v)
            for m, v in sorted(result, key=lambda r: (r[0].get("tier") != "urgent", -r[1]))]


def headline(alerts: list[dict[str, Any]], recent: list[Fired]) -> str:
    """The digest's first lines. Written here, because the local model once said "nothing needs
    attention" on a day with two urgent alerts, and this is the part Chris must be able to trust."""
    firing = sorted({(a["labels"].get("tier") != "urgent", a["labels"]["alertname"]) for a in alerts})
    now_names = {name for _, name in firing}
    over = [name for name, tier, _ in recent if tier == "urgent" and name not in now_names]
    said = ("Firing now: " + ", ".join(name + ("" if quiet else " (urgent)") for quiet, name in firing)
            if firing else "No alert is firing now") + "."
    if over:
        said += " Urgent alerts in the last 24 hours that have since stopped: " + ", ".join(over) + "."
    return said


def fired(alerts: list[dict[str, Any]], recent: list[Fired], now: datetime) -> Block:
    firing = {a["labels"]["alertname"] for a in alerts}
    lines = [f"- {name} ({tier}): fired for about {minutes:.0f} minutes in all, "
             + ("still firing" if name in firing else "over now") for name, tier, minutes in recent]
    return Block("Alerts in the last 24 hours", now, _rows(lines, "None."))


def waiting(alerts: list[dict[str, Any]], now: datetime) -> Block:
    lines = [f"- {a['labels']['alertname']} ({a['labels'].get('tier')}), since {a['startsAt'][:16]}: "
             f"{str(a.get('annotations', {}).get('summary', ''))[:MAX_LINE]}" for a in alerts]
    return Block("Alerts firing now", now, _rows(lines, "None."))


_LINE_TIME = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)\s*")


Kind = tuple[int, datetime, datetime, str]  # how many times, first, last, the newest line


@dataclass(frozen=True)
class Errors:
    """A day's error lines, grouped by code. `since` is set when there were too many to read them all."""

    lines: int
    kinds: list[Kind]
    since: datetime | None = None


def errors(appliance: Appliance, now: datetime) -> Errors:
    start, end = now - timedelta(hours=24), now
    # Lines that differ only in their numbers are one kind. Listed one by one, a job failing every
    # five minutes filled the list, and the model took the oldest line shown for the start.
    kinds: dict[str, Kind] = {}
    total, page = 0, []
    # Newest first, a page at a time: on a noisy day the newest page alone covered only two hours.
    for _ in range(MOST_PAGES):
        page = appliance.logs(f'{{host="mac"}} {ERRORS} {NOT_OURS}', start, end, LOG_PAGE)
        total += len(page)
        for at, line in reversed(page):
            line = _LINE_TIME.sub("", line.strip())
            key = re.sub(r"(?<![0-9a-f])[a-f]*+[0-9][0-9a-f]*+", "#", line)
            count, _, last, newest = kinds.get(key, (0, at, at, line[:MAX_LINE]))
            kinds[key] = (count + 1, at, last, newest)
        if len(page) < LOG_PAGE or page[0][0] >= end:
            break
        end = page[0][0]
    found = sorted(kinds.values(), key=lambda k: k[2], reverse=True)
    return Errors(total, found, page[0][0] if len(page) >= LOG_PAGE else None)


def _times(kind: Kind) -> str:
    count, first, last, line = kind
    return (f"- {count} times, first {first:%d %b %H:%M}, last {last:%d %b %H:%M}: " if count > 1
            else f"- once, {last:%d %b %H:%M}: ") + line


def error_counts(found: Errors, now: datetime) -> Block:
    shown = [_times(k) for k in found.kinds[:MAX_KINDS]]
    if len(found.kinds) > MAX_KINDS:
        shown.append(f"[{len(found.kinds) - MAX_KINDS} older kinds left out]")
    text = f"{found.lines} log lines mention an error or a refusal, of {len(found.kinds)} kinds"
    if found.since:
        text += f". There were too many to read, so these go back only to {found.since:%d %b %H:%M}"
    return Block("Errors in the logs, last 24 hours", now, text + ":\n" + "\n".join(shown) if found.lines else "None.")


def unusual(found: Errors, health: Block) -> str:
    """The digest's list of repeated errors and missing measurements. Written here, because the local
    model called three such days normal in its first test (24 December 2026)."""
    parts = []
    # The most frequent first: the newest are in the facts, and one that keeps failing matters more.
    repeated = sorted((k for k in found.kinds if k[0] >= REPEATED), key=lambda k: k[0], reverse=True)
    if repeated:
        lines = [_times(k) for k in repeated[:MAX_REPEATED]]
        if len(repeated) > MAX_REPEATED:
            lines.append(f"- and {len(repeated) - MAX_REPEATED} more kinds")
        back = f"since {found.since:%d %b %H:%M}, as there were too many to read" if found.since else "in the last 24 hours"
        parts.append(f"Errors that repeated {back}:\n" + "\n".join(lines))
    if missing := [line[2:].removesuffix(NO_DATA) for line in health.text.splitlines() if line.endswith(NO_DATA)]:
        parts.append("Not measured, so not known to be healthy:\n" + "\n".join(f"- {label}" for label in missing))
    return "\n\n".join(parts)


def logs_around(appliance: Appliance | Looked, alertname: str, began: datetime, now: datetime) -> list[Block]:
    start = max(began - timedelta(minutes=30), now - timedelta(hours=24))
    where, title = 'host="mac"', "Log lines mentioning errors"
    if alertname in BATCH_CANT_CAUSE:
        where += f', filename!~"{LOGS}/({"|".join(BATCH_LOGS)})[.]log"'
        title += ", leaving out the price and reporting jobs, which can't cause this alert"
    blocks = [_log_block(title, appliance.logs(f"{{{where}}} {ERRORS} {NOT_OURS}", start, now, MAX_LOG_LINES + 1), now)]
    name = LOG_FOR_ALERT.get(alertname)
    if name:
        blocks.append(_log_block(f"The end of {name}", appliance.logs(
            f'{{filename="{LOGS}/{name}"}}', now - timedelta(hours=36), now, MAX_LOG_LINES + 1), now))
    return blocks


def _log_block(source: str, lines: list[tuple[datetime, str]], now: datetime) -> Block:
    shown = [f"{at:%d %b %H:%M:%S} {line.strip()[:MAX_LINE]}" for at, line in lines[-MAX_LOG_LINES:]]
    if len(lines) > MAX_LOG_LINES:
        shown.insert(0, "[older lines left out]")
    return Block(source, now, "\n".join(shown) or "None.")


def trials(appliance: Appliance, now: datetime) -> list[Block]:
    """A model trial stops the local model on purpose (B219). Said only when there was one in the last day."""
    events, _ = appliance.events("model.trial", now - timedelta(days=1), 20)
    if not events:
        return []
    said = {"started": "a trial began: the local model server (vllm) was stopped on purpose",
            "finished": "that part of the trial ended"}
    lines = []
    for event in events:
        line = said.get(event["payload"].get("state"), "a trial note")
        if event["payload"].get("usual_model_back") is False:
            line += ", but the usual model did NOT come back"
        lines.append(f"- {datetime.fromisoformat(event['at']).astimezone(ZoneInfo('Europe/London')):%a %H:%M}: {line}")
    return [Block("Model trials in the last day", now, "\n".join(lines))]


def alert_block(alert: dict[str, Any], now: datetime) -> Block:
    labels = {k: v for k, v in sorted(alert["labels"].items()) if k not in ("tier", "decision")}
    notes = alert.get("annotations", {})
    return Block("The alert", now, "\n".join([
        f"Name: {alert['labels']['alertname']}", f"Firing since: {alert['startsAt'][:19]}",
        f"Labels: {', '.join(f'{k}={str(v)[:60]}' for k, v in labels.items())}",
        f"Summary: {str(notes.get('summary', ''))[:200]}", f"Description: {str(notes.get('description', ''))[:800]}"]))
