"""The reports the app draws from the Mac's own figures (decision B382). Code only: no model.

The same facts the nightly copy sends to Oracle (what the install read from the repository, and what
Prometheus holds), with the journal beside them. The Today screen's job builds the file once an hour.
What only Oracle works out, the strategy tests on past prices, isn't here, and the page says so.

Each report is blocks of a heading, column names and rows of words, so the page needs no rules of its own.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform.journal import Event, Journal

UK = ZoneInfo("Europe/London")
AGENT = "spiffe://platform/agent/"
LATEST = 40  # the most rows of anything that only grows


def _when(at: str) -> str:
    local = datetime.fromisoformat(at).astimezone(UK)
    return f"{local:%d %b %Y, %H:%M}"


def _words(value: Any) -> str:
    return "" if value is None else str(value)


def block(title: str, columns: list[str], rows: Iterable[Iterable[Any]], note: str = "") -> dict[str, Any]:
    return {"title": title, "note": note, "columns": columns, "rows": [[_words(v) for v in row] for row in rows]}


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def infrastructure(daily: dict[str, Any] | None) -> list[dict[str, Any]]:
    if daily is None:
        return [block("Not read", [], [], "The Mac's monitoring couldn't be asked when this was made.")]
    use, jobs = daily["utilisation"], daily["jobs"]
    newest = max((u["day"] for u in use), default="")

    def shown(unit: str, value: float) -> str:
        return f"${value:.2f}" if unit == "$" else f"{value:.1f}%" if unit == "%" else f"{value:.1f} {unit}"

    def against(u: dict[str, Any]) -> str:  # the targets of B108 and B134, for CPU over a day
        if u["what"] != "CPU" or u["host"] == "Watchman":
            return ""
        low, high = (50, 60) if u["host"] == "Mac" else (80, 101)
        return "Above" if u["average"] > high else "On target" if u["average"] >= low else "Below"

    week = sorted({j["day"] for j in jobs})[-7:]
    return [
        block(f"Last full day, {newest or 'none yet'}", ["Where", "What", "Average", "Highest", "Against target"],
              [[u["host"], u["what"], shown(u["unit"], u["average"]), shown(u["unit"], u["peak"]), against(u)]
               for u in use if u["day"] == newest], "Targets: Mac CPU 50 to 60%, database CPU 80% or more."),
        block("When each job last worked", ["Day", "Job", "Last worked"],
              [[j["day"], j["job"], f"{datetime.fromisoformat(j['finished_at']).astimezone(UK):%H:%M}"
                if j["finished_at"] else "No success seen"] for j in sorted(jobs, key=lambda j: (j["day"], j["job"]), reverse=True)
               if j["day"] in week]),
    ]


def clean_days(journal: Journal) -> tuple[int, str]:
    """As B160 counts them: UK days with a clean practice check since the last mismatch."""
    days: set[str] = set()
    last = ""
    checks = [e for kind in ("reconcile.clean", "reconcile.halted") for e in journal.events(kind=kind) if e.payload.get("book") == "demo"]
    for e in sorted(checks, key=lambda e: e.seq):
        if e.kind == "reconcile.halted":
            days.clear()
        else:
            last = datetime.fromisoformat(e.at).astimezone(UK).date().isoformat()
            days.add(last)
    return len(days), last


def investment(journal: Journal, facts: dict[str, Any]) -> list[dict[str, Any]]:
    names = {s["id"]: s["name"] for s in facts.get("strategies", [])}
    count, last = clean_days(journal)
    runs = list(journal.events(kind="investment.run"))[-LATEST:]
    return [
        block("Real money", ["Position", "Clean practice days", "Last clean day"],
              [["No real money is invested yet.", f"{min(count, 7)} of 7", last or "None yet"]]),
        block("Investment engine runs", ["When", "Account", "Strategy", "Result", "Orders", "Why it stopped"],
              [[_when(e.at), _capital(_words(e.payload.get("venue"))), names.get(e.payload.get("strategy"), e.payload.get("strategy")),
                "Clean" if e.payload.get("outcome") == "ok" else "Stopped", len(e.payload.get("orders") or []), e.payload.get("reason")]
               for e in reversed(runs)]),
        block("Strategy tests on past prices", [], [],
              "These are worked out inside Oracle and aren't copied back to the Mac yet, so they are only in the Oracle app."),
    ]


def strategies(facts: dict[str, Any]) -> list[dict[str, Any]]:
    return [block(s["name"], ["Status", "Since", "What it does"],
                  [[_capital(s["status"]), s["since"], s["description"]]],
                  f"A change to these rules is agreed but not built yet ({s['changes_coming']})." if s["changes_coming"] else "")
            for s in facts.get("strategies", [])]


def changes(facts: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    made = facts.get("changes", [])
    recent = [c for c in made if now - datetime.fromisoformat(c["at"]) < timedelta(days=7)]
    kinds = sorted({c["kind"] for c in recent})
    return [
        block("The last 7 days, by kind", ["Kind", "Changes"], [[_capital(k), sum(c["kind"] == k for c in recent)] for k in kinds]),
        block("Latest changes", ["When", "Change", "Kind", "Pull request"],
              [[_when(c["at"]), c["title"], _capital(c["kind"]), c["pull_request"]] for c in made[:LATEST]]),
        block("Optimisations and what they aimed for", ["When", "Change", "Measure", "Target"],
              [[_when(c["at"]), c["title"], c["metric"], c["target"]] for c in made if c["kind"] == "optimisation"][:LATEST]),
    ]


def agents(journal: Journal, facts: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    seen: dict[str, list[datetime]] = {}
    for e in journal.events():
        if e.actor.startswith(AGENT):
            seen.setdefault(e.actor.removeprefix(AGENT), []).append(datetime.fromisoformat(e.at))

    def row(a: dict[str, Any]) -> list[Any]:
        mine = seen.get(a["name"], [])
        return [_capital(a["name"].replace("-", " ")), _capital(a["status"]), _capital(a["area"].replace("-", " ")),
                f"{a['permission_level']} {a['permission']}", a["description"], a["labels"],
                None if a["budget_usd"] is None else f"${a['budget_usd']:g}",
                _when(max(mine).isoformat()) if mine else "", sum(now - at < timedelta(days=30) for at in mine) if mine else ""]

    return [block("Agent register", ["Agent", "Status", "Area", "May", "What it does", "Special access", "Claude a month",
                                     "Last seen", "Records in 30 days"], [row(a) for a in facts.get("agents", [])])]


def _scores(journal: Journal) -> dict[tuple[str, str, str | None], tuple[Event, int, int, float | None]]:
    """The newest run of each model on each version of each test, as the journal has it (B216)."""
    found: dict[tuple[str, str, str | None], tuple[Event, int, int, float | None]] = {}
    claude: dict[str, dict[str, Event]] = {}
    for e in journal.events(kind="model.eval"):
        p, s = e.payload, e.payload.get("summary") or {}
        found[str(p.get("test") or "short-questions"), str(p.get("model")), p.get("suite_sha256")] = (
            e, s.get("passed", 0), s.get("total", 0), s.get("latency_p50_s"))
    for e in journal.events(kind="agent.eval"):
        p = e.payload
        times = [c["seconds"] for c in p.get("cases", []) if isinstance(c.get("seconds"), (int, float))]
        found[f"{p.get('agent')}-days", str(p.get("model")), None] = (
            e, p.get("passed", 0), p.get("total", 0), statistics.median(times) if times else None)
    for e in journal.events(kind="ops.eval"):  # Claude is asked one case at a time (B174)
        claude.setdefault(str(e.payload.get("model")), {})[str(e.payload.get("case"))] = e
    for model, cases in claude.items():
        held = list(cases.values())
        times = [e.payload["seconds"] for e in held if isinstance(e.payload.get("seconds"), (int, float))]
        found["ops-days", model, None] = (max(held, key=lambda e: e.seq), sum(not e.payload.get("failed") for e in held), len(held),
                                          statistics.median(times) if times else None)
    return found


def models(journal: Journal, facts: dict[str, Any]) -> list[dict[str, Any]]:
    named = {m["weights"]: m["name"] for m in facts.get("models", []) if m.get("weights")}
    tests = {t["id"]: t for t in facts.get("model_tests", [])}
    rows = []
    for (test, weights, questions), (event, passed, total, seconds) in _scores(journal).items():
        today = tests.get(test, {}).get("questions")
        older = bool(questions and today and questions != today)
        rows.append(((tests.get(test, {}).get("name", test), older, -passed / total if total else 1, seconds or 0),
                     [tests.get(test, {}).get("name", test), named.get(weights, weights), f"{passed} of {total}",
                      None if seconds is None else f"{seconds:.1f}", _when(event.at),
                      "Older questions, so it doesn't compare with later scores" if older else ""]))
    return [
        block("Which model does which job", ["Agent", "Job", "Done by", "The judgement Claude is paid for"],
              [[j.get("agent"), j.get("job"), j.get("done_by"), j.get("judgement")] for j in facts.get("model_jobs", [])]),
        block("Scores, best first", ["Test", "Model", "Right", "Seconds to answer", "Ran", "Note"], [r for _, r in sorted(rows, key=lambda r: r[0])]),
        block("Every model considered", ["Model", "Status", "Size", "Licence", "Why"],
              [[m["name"], _capital(m["status"]), f"{m['size_gb']:g} GB" if m.get("size_gb") else "", m["licence"], m["why"]]
               for m in facts.get("models", [])]),
    ]


def compliance(facts: dict[str, Any]) -> list[dict[str, Any]]:
    items = facts.get("compliance_items", [])
    return [
        block("By standard", ["Standard", "Met", "Partly", "Not met", "You check"],
              [[s["name"], f"{s['met']} of {s['met'] + s['partly'] + s['not_met'] + s['you_check']}", s["partly"], s["not_met"], s["you_check"]]
               for s in facts.get("compliance_standards", [])],
              "Met means a test proves it in the code, not that it has been checked on the live machines."),
        block("What we do not fully meet, and why", ["Area", "Status", "What is missing", "Why it matters"],
              [[i.get("theme"), i["status"], i["what"], i.get("why")] for i in items if i["kind"] == "open"]),
        block("Waiting for you to check", ["What to check", "Controls"],
              [[i["what"], i["controls"]] for i in items if i["kind"] == "check"]),
    ]


def overview(journal: Journal, facts: dict[str, Any], daily: dict[str, Any] | None, now: datetime) -> list[dict[str, Any]]:
    held = facts.get("agents", [])
    count, _ = clean_days(journal)
    live, off, planned = (sum(a["status"] == s for a in held) for s in ("live", "switched off", "planned"))
    rows = [["Agents", f"{live} live", f"{off} switched off, {planned} planned"],
            ["Strategies", len(facts.get("strategies", [])), ""],
            ["Real money", "None yet", f"Practice account: {min(count, 7)} of 7 clean days"],
            ["Changes", sum(now - datetime.fromisoformat(c["at"]) < timedelta(days=7) for c in facts.get("changes", [])), "in the last 7 days"]]
    for host, what, label, note in (("Mac", "CPU", "Mac CPU", "average over the last full day, target 50 to 60%"),
                                    ("Database", "CPU", "Database CPU", "average over the last full day, target 80% or more")):
        mine = [u for u in (daily or {}).get("utilisation", []) if u["host"] == host and u["what"] == what]
        rows.append([label, f"{max(mine, key=lambda u: u['day'])['average']:.0f}%" if mine else "No data", note])
    return [block("Overview", ["", "Now", ""], rows)]


def build(journal: Journal, facts: dict[str, Any] | None, daily: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    held = facts or {}
    made = [("overview", "Overview", overview(journal, held, daily, now)),
            ("infrastructure", "Infrastructure", infrastructure(daily)),
            ("investment", "Investment", investment(journal, held)),
            ("strategies", "Strategies", strategies(held)),
            ("changes", "Changes", changes(held, now)),
            ("agents", "Agents", agents(journal, held, now)),
            ("models", "Models", models(journal, held)),
            ("compliance", "Compliance", compliance(held))]
    return {"made": _when(now.isoformat()), "complete": facts is not None,
            "reports": [{"id": i, "name": n, "blocks": b} for i, n, b in made]}
