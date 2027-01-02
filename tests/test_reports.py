"""The reports the app draws from the Mac's figures (decision B382), and the daily digest on Today."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_platform.host import reports, today_page
from agent_platform.journal import Journal
from agent_platform.pages.today import Today
from agent_platform.reporting import facts

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2027, 1, 2, 18, 0, tzinfo=UTC)
AT = NOW.isoformat(timespec="microseconds")


def say(journal, actor, kind, payload):
    journal.append(f"spiffe://platform/{actor}", kind, payload, at=AT)


def blocks(made, name):
    return {b["title"]: b for b in next(r for r in made["reports"] if r["id"] == name)["blocks"]}


def test_every_page_of_the_oracle_app_has_a_report_in_the_app(tmp_path):
    with Journal(tmp_path / "j.db") as journal:
        made = reports.build(journal, facts.from_checkout(ROOT), {"utilisation": [], "jobs": []}, NOW)
    oracle = sorted(p.stem.split("-", 1)[1] for p in (ROOT / "apex/pages").glob("p0000[1-9]*.apx"))
    assert sorted(r["id"] for r in made["reports"]) == oracle and made["complete"]
    assert all(len(row) == len(b["columns"]) for r in made["reports"] for b in r["blocks"] for row in b["rows"])
    assert blocks(made, "agents")["Agent register"]["rows"] and blocks(made, "compliance")["By standard"]["rows"]


def test_the_journal_fills_investment_and_scores(tmp_path):
    with Journal(tmp_path / "j.db") as journal:
        say(journal, "system/investment", "reconcile.clean", {"book": "demo"})
        say(journal, "system/investment", "investment.run", {"venue": "demo", "strategy": "x", "outcome": "ok", "orders": [1, 2]})
        say(journal, "system/eval", "agent.eval", {"agent": "ops", "model": "m", "passed": 3, "total": 4, "cases": [{"seconds": 2.0}]})
        made = reports.build(journal, None, None, NOW)
    assert blocks(made, "investment")["Real money"]["rows"][0][1] == "1 of 7"
    assert blocks(made, "investment")["Investment engine runs"]["rows"][0][3:5] == ["Clean", "2"]
    assert blocks(made, "models")["Scores, best first"]["rows"][0][:4] == ["ops-days", "m", "3 of 4", "2.0"]
    assert not made["complete"] and blocks(made, "infrastructure")["Not read"]["note"]


def test_the_digest_is_on_today_only_while_it_is_recent_and_from_ops(tmp_path):
    with Journal(tmp_path / "j.db") as journal:
        say(journal, "agent/ops", "ops.digest", {"text": "All quiet."})
        say(journal, "agent/news", "ops.digest", {"text": "Not ops."})
    held = today_page.digest(tmp_path / "j.db", NOW)
    assert held and held["text"] == "All quiet."
    assert today_page.digest(tmp_path / "j.db", NOW + timedelta(hours=37)) is None
    (tmp_path / "status.json").write_text(json.dumps({"written": NOW.isoformat(), "digest": held}))
    view = Today(tmp_path / "status.json", lambda: 0, now=lambda: NOW).view()
    assert view["digest"] == {"written": "18:00 on Saturday 2 January", "text": "All quiet."}


def test_the_reports_are_built_once_an_hour(tmp_path, monkeypatch):
    monkeypatch.setattr(facts, "prometheus", lambda *a: [])
    path = tmp_path / "reports.json"
    with Journal(tmp_path / "j.db"):
        pass
    today_page.report(tmp_path / "j.db", tmp_path / "none.json", path, datetime.now(UTC))
    first = path.stat().st_mtime_ns
    today_page.report(tmp_path / "j.db", tmp_path / "none.json", path, datetime.now(UTC))
    assert path.stat().st_mtime_ns == first and json.loads(path.read_text())["reports"]
