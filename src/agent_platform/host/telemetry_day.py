"""One journal event a day with what the platform used (decision B253).

Prometheus and Loki forget after 30 days. This keeps the day's figures for good, and the nightly copy
takes them to the reporting database. It runs before the backup, and adds any of the last 14 days that
is missing, so a night with the Mac off loses nothing. Days are whole UTC days, as in the reports.

Each day says how much of it was measured. Without that, a day with the measuring stopped would look
like a day when nothing ran. A day on which nothing at all was measured gets no event.

It also works out each timed job's habits from the same log, for two alerts (B422): when it last
worked and the longest it usually goes between runs, and how long it took yesterday against what it
usually takes. Nothing is listed by hand: a job is watched once its own runs have shown a rhythm, so
one that runs only when asked is left alone.

Last, it works out what sizes the containers need, from the same figures (host/sizing.py, B433).

    python -m agent_platform.host.telemetry_day --journal ... --textfile-dir ... --total-gb ...
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import median

from agent_platform.host import runs, textfile
from agent_platform.journal import Journal

ACTOR = "spiffe://platform/system/telemetry"
KIND = "telemetry.day"
DAYS = 14
PROMETHEUS, LOKI = ("127.0.0.1", 9090, "/api/v1/query"), ("127.0.0.1", 3100, "/loki/api/v1/query")
MAX_ANSWER = 8 * 1024 * 1024
MB = runs.MB

WATCHED = 60  # days of runs that show a job's habits
RHYTHM = 8  # gaps between runs that must look alike before a job is watched
SLOW_DAYS = 5  # days a job must have run before "usual" means anything
# Work that leaves no line in the runs log, watched by its journal entry instead.
ENTRIES = {"news.digest": "news-digest"}

Labels = dict[str, str]
Ask = Callable[[str, datetime], list[tuple[Labels, float]]]


class DayError(Exception):
    """The day could not be read, so nothing was written for it."""


def asker(place: tuple[str, int, str]) -> Ask:
    host, port, path = place

    def ask(query: str, at: datetime) -> list[tuple[Labels, float]]:
        connection = http.client.HTTPConnection(host, port, timeout=60)
        try:
            connection.request("GET", f"{path}?{urllib.parse.urlencode({'query': query, 'time': f'{at.timestamp():.0f}'})}")
            answer = connection.getresponse()
            body = answer.read(MAX_ANSWER)
            if answer.status != 200:
                raise DayError(f"port {port} refused a question ({answer.status})")
            return [(row["metric"], float(row["value"][1])) for row in json.loads(body)["data"]["result"]]
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError) as exc:
            raise DayError(f"port {port} could not be asked ({type(exc).__name__})") from None
        finally:
            connection.close()
    return ask


def jobs(lines: Iterable[str], day: date) -> list[dict]:
    """Every job that ended that day, the most time first."""
    start = f'{{"at": "{day.isoformat()}T'  # the way runs.line writes it, so other days cost nothing to skip
    held: dict[tuple[str, str], list[dict]] = {}
    for text in lines:
        if not text.startswith(start):
            continue
        try:
            run = json.loads(text)
            held.setdefault((run["job"], run["where"]), []).append(run)
        except (ValueError, KeyError, TypeError):
            continue  # half a line, after a power cut
    out = [{
        "job": job, "where": where, "runs": len(every), "not_ok": sum(r["exit"] not in (0, None) for r in every),
        "seconds": round(sum(r["seconds"] for r in every), 1), "longest_seconds": max(r["seconds"] for r in every),
        "cpu_seconds": round(sum(r["cpu_seconds"] for r in every), 1), "peak_mb": max(r["memory_mb"] for r in every),
    } for (job, where), every in held.items()]
    return sorted(out, key=lambda j: (-j["seconds"], j["job"]))


def _one(rows: list[tuple[Labels, float]], digits: int = 3) -> float | None:
    return round(rows[0][1], digits) if rows else None


def _by(rows: list[tuple[Labels, float]], label: str, scale: float = 1.0) -> dict[str, float]:
    return {labels.get(label, ""): round(value / scale, 1) for labels, value in rows}


def _use(prometheus: Ask, end: datetime, kind: str) -> list[dict]:
    """Each container's or service's day. The peak is the highest seen, 30 seconds apart."""
    name = f"platform_{kind}"
    cpu = _by(prometheus(f"sum by ({kind}) (increase({name}_cpu_seconds[1d]))", end), kind)
    average = _by(prometheus(f"avg by ({kind}) (avg_over_time({name}_memory_bytes[1d]))", end), kind, MB)
    peak = _by(prometheus(f"max by ({kind}) (max_over_time({name}_memory_bytes[1d]))", end), kind, MB)
    limit = _by(prometheus(f"max by ({kind}) (last_over_time({name}_memory_limit_bytes[1d]))", end), kind, MB) \
        if kind == "container" else {}
    return [{kind: who, "cpu_seconds": cpu.get(who, 0.0), "average_mb": average.get(who), "peak_mb": top,
             **({"limit_mb": limit.get(who)} if limit else {})} for who, top in sorted(peak.items())]


def _asked(loki: Ask, end: datetime, stream: str) -> list[dict]:
    """Requests in one of the gateway's two logs, by who asked and for what."""
    rows = loki('sum by (attributes_agent, attributes_listener, attributes_host) '
                f'(count_over_time({{job="{stream}"}} | json [1d]))', end)
    out = [{"agent": labels.get("attributes_agent", "").rpartition("/")[2] or "unknown",
            "listener": labels.get("attributes_listener", ""), "host": labels.get("attributes_host", ""),
            "requests": int(value)} for labels, value in rows]
    return sorted(out, key=lambda r: (-r["requests"], r["agent"], r["host"]))


def summary(day: date, prometheus: Ask, loki: Ask, lines: Iterable[str]) -> dict | None:
    end = datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)
    # The share of the day's five-minute pieces in which the part was measured at least once.
    measured = {labels.get("part", ""): round(value / 288, 3) for labels, value in prometheus(
        "sum_over_time((changes(platform_telemetry_sampled_timestamp_seconds[5m]) > bool 0)[1d:5m])", end)}
    ran = jobs(lines, day)
    if not ran and not any(measured.values()):
        return None
    return {
        "day": day.isoformat(), "measured": measured, "jobs": ran,
        "graphics": {
            "average_busy": _one(prometheus("avg_over_time(platform_gpu_busy_ratio[1d])", end)),
            "peak_busy": _one(prometheus("max_over_time(platform_gpu_busy_ratio[1d])", end)),
            "peak_mb": _one([(k, v / MB) for k, v in prometheus("max_over_time(platform_gpu_memory_bytes[1d])", end)], 1),
        },
        "containers": _use(prometheus, end, "container"), "services": _use(prometheus, end, "service"),
        "gateway": {
            "allowed": _asked(loki, end, "gateway-allowed"), "refused": _asked(loki, end, "gateway"),
            # Envoy's own count. Well above the sum of the list means that some of the log was lost.
            "allowed_by_envoys_count": _one(prometheus("sum(increase(envoy_http_ext_authz_ok[1d]))", end), 0),
        },
    }


def worked(lines: Iterable[str], now: datetime) -> dict[str, list[tuple[datetime, float]]]:
    """Each Mac job's runs that ended well in the last 60 days: when, and how long each took."""
    first = now - timedelta(days=WATCHED)
    held: dict[str, list[tuple[datetime, float]]] = {}
    for text in lines:
        try:
            run = json.loads(text)
            at = datetime.fromisoformat(run["at"])
            if run["where"] == "mac" and run["exit"] == 0 and first <= at <= now:
                held.setdefault(str(run["job"]), []).append((at, float(run["seconds"])))
        except (ValueError, KeyError, TypeError):
            continue
    return held


def rhythm(times: Sequence[datetime]) -> float | None:
    """The longest of a job's last eight gaps, in seconds, if they look alike. None: too few runs, or it
    runs when asked and keeps no timetable."""
    recent = sorted(times)[-(RHYTHM + 1):]
    gaps = [(b - a).total_seconds() for a, b in zip(recent, recent[1:], strict=False)]
    if len(gaps) < RHYTHM or max(gaps) > 3 * median(gaps):
        return None
    return max(gaps)


def habits(ran: Mapping[str, Sequence[tuple[datetime, float]]], entries: Mapping[str, Sequence[datetime]],
           now: datetime) -> list[textfile.Gauge]:
    """What the two alerts read: for each job with a rhythm, when it last worked and its longest usual gap,
    and for each job that ran yesterday, its longest run against the middle of its earlier days."""
    out = []
    times = {**{job: [at for at, _ in runs_] for job, runs_ in ran.items()}, **entries}
    for task, when in sorted(times.items()):
        gap = rhythm(when)
        if gap is not None:
            out += [textfile.Gauge("platform_job_last_ok_timestamp_seconds", "When the job last ended well.",
                                   max(when).timestamp(), {"task": task}),
                    textfile.Gauge("platform_job_usual_gap_seconds", "The longest of its last eight gaps between runs.",
                                   gap, {"task": task})]
    yesterday = now.astimezone(UTC).date() - timedelta(days=1)
    for task, runs_ in sorted(ran.items()):
        longest: dict[date, float] = {}
        for at, seconds in runs_:
            day = at.astimezone(UTC).date()
            longest[day] = max(longest.get(day, 0.0), seconds)
        earlier = [seconds for day, seconds in longest.items() if day < yesterday]
        if yesterday in longest and len(earlier) >= SLOW_DAYS:
            out += [textfile.Gauge("platform_job_day_longest_seconds", "Its longest run yesterday.",
                                   longest[yesterday], {"task": task}),
                    textfile.Gauge("platform_job_usual_longest_seconds", "The middle of its longest run on earlier days.",
                                   median(earlier), {"task": task})]
    return out


def run(journal: Journal, now: datetime, prometheus: Ask, loki: Ask, log: Path) -> list[str]:
    """Write every whole day that is missing. Returns the days written."""
    written = {e.payload.get("day") for e in journal.events(kind=KIND)}
    today = now.astimezone(UTC).date()
    done = []
    for back in range(DAYS, 0, -1):
        day = today - timedelta(days=back)
        if day.isoformat() in written:
            continue
        with log.open(encoding="utf-8", errors="replace") as lines:
            found = summary(day, prometheus, loki, lines)
        if found:
            journal.append(ACTOR, KIND, found)
            done.append(day.isoformat())
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.telemetry_day", description=__doc__.splitlines()[0])
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--log", type=Path, default=runs.LOG)
    parser.add_argument("--textfile-dir", type=Path, required=True)
    from agent_platform.host import sizing  # it asks Prometheus through this module
    sizing.arguments(parser)
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    at = now.isoformat(timespec="seconds")
    try:
        with Journal(args.journal) as journal:
            done = run(journal, now, asker(PROMETHEUS), asker(LOKI), args.log)
            first = (now - timedelta(days=WATCHED)).isoformat()
            entries = {task: [datetime.fromisoformat(e.at) for e in journal.events(kind=kind) if e.at >= first]
                       for kind, task in ENTRIES.items()}
        with args.log.open(encoding="utf-8", errors="replace") as lines:
            found = habits(worked(lines, now), entries, now)
        try:
            with args.log.open(encoding="utf-8", errors="replace") as lines:
                sizes = sizing.plan(asker(PROMETHEUS), lines, sizing.split(args), now)
            found += sizing.gauges(sizes)
            print(sizing.report(sizes))
        except DayError as exc:
            print(f"Sizes not worked out: {exc}")  # the rest of the night's figures still count
        textfile.write(args.textfile_dir, "telemetry_day.prom", [*found, textfile.Gauge(
            "platform_telemetry_day_last_success_timestamp_seconds",
            "When the daily summary last found nothing missing.", now.timestamp())])
    except (DayError, OSError, ValueError) as exc:
        print(f"{at} FAIL  {exc}", file=sys.stderr)
        return 1
    print(f"{at} PASS  {'written: ' + ', '.join(done) if done else 'nothing was missing'}")
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("telemetry-day", main))
