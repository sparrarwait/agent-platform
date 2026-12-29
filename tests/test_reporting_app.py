"""The reporting app: what it is fed, what its schema may do, and its source (B124, B125, B127, B176)."""

from __future__ import annotations

import http.client
import json
import re
import shutil
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from test_mac_ansible import VARS, _plist, _role_tasks
from test_reporting_export import READY, needs_jq, reporting_db

from agent_platform.backup import nightly
from agent_platform.identity import registry
from agent_platform.reporting import browser_rule, export, facts

ROOT = Path(__file__).resolve().parent.parent
SQL = (ROOT / "infra" / "oci" / "reporting" / "app.sql").read_text()
APP = ROOT / "apex"
NOW = datetime(2026, 12, 23, 4, 30, tzinfo=UTC)


# --- the register, the strategy cards and the change log ------------------------------------


def test_the_register_shows_every_agent_and_idea():
    reg = registry.load()
    rows = {a["name"]: a for a in facts.agents(reg)}
    assert set(rows) == set(reg.agents) | {p.name for p in reg.planned}
    assert rows["ops"]["status"] == "live" and "kill switch" in rows["ops"]["labels"]
    assert "broker" in rows["execution"]["labels"]
    assert (rows["chaos"]["status"], rows["chaos"]["permission"]) == ("live", "break on purpose")


def test_the_model_registry_reaches_the_app_without_typed_scores():
    """Scores are joined in the database from the journal, by the exact name of the weights (B216)."""
    sent = facts.models(ROOT, registry.load())
    assert set(sent) == {"models", "model_tests", "model_jobs", "model_agents"}
    json.dumps(sent)
    assert not any("score" in key for rows in sent.values() for row in rows for key in row)
    [ours] = [t["questions"] for t in sent["model_tests"] if t["id"] == "short-questions"]
    assert re.fullmatch(r"[0-9a-f]{64}", ours)
    for name in sent:
        assert f"$.{name}[*]" in SQL
    scores = SQL.split("VIEW reporting.app_model_scores", 1)[1].split(";", 1)[0]
    assert all(f"kind = '{kind}'" in scores for kind in ("model.eval", "agent.eval", "ops.eval"))
    # Equal scores are settled by the time to answer, then by size (B219).
    assert re.search(r"n\.passed / .*?DESC.*?n\.seconds.*?m\.size_gb.*?AS best", scores, re.S)
    assert "order by test_place, test, best" in (ROOT / "apex/pages/p00007-models.apx").read_text()


def test_the_compliance_register_reaches_the_app():
    sent = facts.compliance_page(ROOT)
    assert set(sent) == {"compliance_standards", "compliance_items"} and all(sent.values())
    for name, rows in sent.items():
        table = SQL.split(f"INSERT INTO reporting.facts_{name} (", 1)[1].split(";", 1)[0]
        assert f"$.{name}[*]" in table and all(f"'$.{key}'" in table for key in rows[0])
    page = (APP / "pages" / "p00008-compliance.apx").read_text()
    assert "Met means a test proves it in the code" in page and "Nothing yet" not in page
    for view in ("gaps", "checks"):  # an empty list would read as everything being met
        body = SQL.split(f"VIEW reporting.app_compliance_{view} AS", 1)[1].split(";", 1)[0]
        assert "'No figures yet." in body and "NOT EXISTS (SELECT 1 FROM reporting.facts_compliance_standards)" in body


def test_every_strategy_card_is_complete_and_names_real_decisions():
    cards = facts.strategies(ROOT)
    assert cards and all(c["description"] and c["status"] in facts.STATUSES for c in cards)


@pytest.fixture
def cards(tmp_path):
    """A repository with three decisions: agreed and built, agreed but planned, and proposed."""
    (tmp_path / "strategies").mkdir()
    (tmp_path / "docs" / "decisions").mkdir(parents=True)
    (tmp_path / "docs" / "decisions" / "enforcement.yaml").write_text(
        "B1: {state: built}\nB2: {state: planned}\nB3: {state: built}\n")
    (tmp_path / "DECISIONS.md").write_text("".join(
        f"| B{n} | x | y | z | {status} | 2026-12-01 |\n" for n, status in ((1, "Agreed"), (2, "Agreed"), (3, "Proposed"))))

    def write(changes="[]", status="paper", text="First line\nof it.\n\nSecond."):
        (tmp_path / "strategies" / "one.md").write_text(
            f"---\nname: One\nstatus: {status}\nsince: 2026-12-01\nscenarios: []\nchanges: {changes}\n---\n{text}\n")
        return facts.strategies(tmp_path)[0]

    return write


@pytest.mark.parametrize(("changes", "coming"), [("[B1]", ""), ("[B1, B2]", "B2"), ("[B3]", "B3")])
def test_change_coming_follows_the_decision_log(cards, changes, coming):
    assert cards(changes)["changes_coming"] == coming


def test_a_card_reads_as_paragraphs(cards):
    assert cards()["description"] == "First line of it.\n\nSecond."


@pytest.mark.parametrize("bad", [{"changes": "[B9]"}, {"status": "soon"}, {"text": ""}])
def test_a_card_with_a_mistake_is_refused(cards, bad):
    with pytest.raises(facts.FactsError, match="one.md"):
        cards(**bad)


def test_a_change_says_only_what_its_pull_request_said():
    stated = facts.change("a" * 40, "2026-12-23T08:00:00Z",
                          "Run it cooler (#12)\n\nWhy.\n\nKind: Optimisation\nMetric: mac-cpu\nTarget: down 5 points\n")
    assert (stated["title"], stated["pull_request"], stated["kind"]) == ("Run it cooler", 12, "optimisation")
    assert (stated["metric"], stated["target"]) == ("mac-cpu", "down 5 points")
    for message in ("Fix the thing (#13)", "Fix it\n\nKind: miracle"):
        assert facts.change("b" * 40, "x", message)["kind"] == "not stated"


def test_the_change_log_needs_no_token():
    log = facts.changes(ROOT)
    assert log and all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", c["at"]) for c in log)


# --- daily summaries ------------------------------------------------------------------------


def test_utilisation_is_one_row_for_each_finished_day():
    asked = []

    def ask(query, start, end):
        asked.append((query, start, end))
        at = datetime(2026, 12, 22, tzinfo=UTC)  # midnight as the 21st ends
        if "timestamp_seconds" in query:
            worked = at - timedelta(hours=20) if "backup" in query else at - timedelta(days=3)
            return [(at.timestamp(), worked.timestamp())]
        return [(at.timestamp(), 55.0 if "avg_over_time" in query else 90.0),
                (at.timestamp() + 86400, float("nan"))]

    found = facts.daily(ask, NOW)
    assert all(end == datetime(2026, 12, 23, tzinfo=UTC) for _, _, end in asked), "today isn't finished"
    assert len(found["utilisation"]) == len(facts.MEASURES), "summaries only, and no made-up numbers"
    assert found["utilisation"][0] == {"day": "2026-12-21", "host": "Mac", "what": "CPU", "unit": "%",
                                       "average": 55.0, "peak": 90.0}
    jobs = {j["job"]: j["finished_at"] for j in found["jobs"]}
    assert jobs["Journal backup"] == "2026-12-21T04:00:00Z"
    assert jobs["Share price fetch"] is None, "a time from an earlier day means it didn't work that day"


def test_prometheus_is_asked_and_a_refusal_is_an_error(monkeypatch):
    asked, answers = [], [(200, {"data": {"result": [{"values": [[1, "2.5"]]}]}}), (200, {"data": {"result": []}}), (400, {})]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            status, body = answers.pop(0)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(facts, "PROMETHEUS", server.server_address)
    now = datetime(2026, 12, 23, tzinfo=UTC)
    assert facts.prometheus("up{a='b'}", now, now) == [(1.0, 2.5)]
    assert facts.prometheus("up", now, now) == []
    with pytest.raises(facts.FactsError, match="400"):
        facts.prometheus("up", now, now)
    server.shutdown()
    server.server_close()
    assert asked[0].startswith("/api/v1/query_range?query=up%7Ba%3D%27b%27%7D&start=") and "step=86400" in asked[0]


def test_the_two_halves_go_to_the_bucket_as_one_file(tmp_path):
    checkout = tmp_path / "report-facts.json"
    checkout.write_text(json.dumps({"commit": "abc", "agents": []}))

    def oci(cmd):
        opt = {cmd[i]: cmd[i + 1] for i in range(4, len(cmd) - 1) if cmd[i].startswith("--")}
        assert opt["--bucket-name"] == export.BUCKET and "--no-overwrite" in cmd
        shutil.copy(opt["--file"], tmp_path / "sent.json")
        return nightly.Proc(0, b"", b"")

    bucket = nightly.Bucket(Path("/oci"), Path("/cfg"), runner=oci, bucket=facts.BUCKET)
    name = facts.send(checkout, bucket, NOW, ask=lambda *_: [])
    assert name == "facts/20261223T043000Z.json"
    sent = json.loads((tmp_path / "sent.json").read_text())
    assert set(sent) == {"made_at", "commit", "agents", "utilisation", "jobs"}
    pattern = re.search(r"REGEXP_SUBSTR\(object_name, '([^']+)'", SQL).group(1)
    assert re.search(pattern, name), "the name the Mac writes is the name the loader looks for"


def test_the_mac_sends_them_after_the_journal():
    mine, journal = _plist("reporting", "reporting-facts.plist.j2"), _plist("reporting", "reporting-export.plist.j2")
    assert tuple(mine["StartCalendarInterval"].values()) > tuple(journal["StartCalendarInterval"].values())
    assert mine["UserName"] == VARS["platform_user"]
    args = mine["ProgramArguments"]
    assert args[args.index("-m") + 1:][:2] == ["agent_platform.reporting.facts", "send"]
    tasks = (ROOT / "mac" / "ansible" / "roles" / "reporting" / "tasks" / "main.yml").read_text()
    assert args[args.index("--checkout") + 1].endswith("/config/report-facts.json") and "/config/report-facts.json" in tasks


# --- the database ---------------------------------------------------------------------------


def test_the_app_can_only_read_views_made_for_it():
    assert "ALTER USER reporting_app READ ONLY" in SQL and "reporting_app NO AUTHENTICATION" in SQL
    grants = re.findall(r"GRANT .*?reporting_app", SQL, re.IGNORECASE)
    assert grants == ["GRANT READ ON reporting.' || v.view_name || ' TO reporting_app"]
    assert r"view_name LIKE 'APP\_%' ESCAPE '\'" in SQL


def test_the_facts_are_taken_whole_or_not_at_all():
    body = SQL.split("PROCEDURE reporting.take_facts", 1)[1].split("\n/\n", 1)[0]
    assert body.index("-20020") < body.index("DELETE FROM")
    assert body.count("COMMIT") == 1 and body.index("COMMIT") > body.rindex("INSERT INTO")
    assert "ROLLBACK" in body
    assert body.count("ERROR ON ERROR COLUMNS") == body.count("JSON_TABLE(") == 11
    for out in ("PUT_OBJECT", "EXPORT_DATA", "DELETE_OBJECT", "UTL_HTTP", "SEND_REQUEST"):
        assert out not in SQL.upper(), out


def test_the_hourly_job_waits_its_turn_and_pages_never_work_out_the_sweeps():
    job = SQL.split("DBMS_SCHEDULER.CREATE_JOB(", 1)[1].split(");", 1)[0]
    assert "BYMINUTE=5'" in job and "'LOW'" in job
    pages = SQL.split("-- The views:", 1)[1]
    assert "reporting.sweep_" not in pages


# --- the app's source -----------------------------------------------------------------------


def _source() -> dict[str, str]:
    return {str(p.relative_to(APP)): p.read_text() for p in APP.rglob("*.apx")}


def test_the_app_reads_only_its_own_views():
    views = set(re.findall(r"VIEW reporting\.(app_\w+)", SQL))
    used = set()
    for name, text in _source().items():
        for query in re.findall(r"```(?:pl)?sql\n(.*?)```", text, re.DOTALL):
            query = re.sub(r"'[^']*'", "''", query)  # words shown on the page aren't tables
            found = [t for t in re.findall(r"\b(?:from|join)\s+(\S+)", query) if t not in ("(select", "dual")]
            assert found, name
            for table in found:
                owner, _, view = table.strip("()").partition(".")
                assert owner == "reporting" and view in views, f"{name}: {table}"
                used.add(view)
    assert used == views, "every view is there because a page shows it"


def test_the_app_has_nothing_that_changes_or_sends_data():
    """Signing in is the only thing a page may run (B124)."""
    for name, text in _source().items():
        processes = re.findall(r"^\s*process (\S+) \(", text, re.MULTILINE)
        assert processes == ([] if "login" not in name else ["clear-page-s-cache", "login"]), name
        for kind in ("form", "interactiveGrid", "formAutoRowProcessing", "executeCode", "restSource", "invokeRestSource"):
            assert not re.search(rf"\btype: {kind}\b", text), f"{name}: {kind}"
        assert not re.search(r"restSource|restEnabledSql|remoteServer|webCredential|dynamicAction [a-z]", text), name
        if "login" not in name:
            assert "authentication: public" not in text, f"{name} must need a sign-in"


def test_every_page_says_how_old_its_data_is():
    shared = _source()["pages/p00000-global-page.apx"]
    assert "reporting.app_freshness" in shared and "userIsAuthenticated" in shared


def test_every_page_is_on_the_menu():
    source = _source()
    menu = source["shared-components/lists.apx"].split("list navigation-menu", 1)[1]
    pages = {int(n) for n in re.findall(r"^page (\d+) \(", "\n".join(source.values()), re.MULTILINE)} - {0, 9999}
    assert {int(n) for n in re.findall(r"page: (\d+)", menu)} == pages


# --- installing it (B177) -------------------------------------------------------------------


@needs_jq
@pytest.mark.parametrize("typed, stored", [("It's a \"test\" & 9", "It''s a \"test\" & 9"), ("", "")])
def test_the_app_goes_in_one_signed_in_request(tmp_path, typed, stored):
    done, calls = reporting_db(tmp_path, "app", [READY, READY], f"admin-password\n{typed}\n")
    assert done.returncode == 0, done.stderr
    asked, sent = [c for c in calls if c["tool"] == "curl"]
    assert "apex_release" in asked["data"] and "CREATE" not in asked["data"]
    assert not any('"test"' in a for a in sent["args"]) and '"test"' not in done.stdout + done.stderr
    sql = sent["data"]
    order = [sql.index(x) for x in ("set define off", "VIEW reporting.database_use", "PROCEDURE reporting.take_facts",
                                    "ADD_WORKSPACE", "wwv_flow_imp.import_begin")]
    assert order == sorted(order)
    assert f"'{stored}';" in sql and "/b/platform-reporting-feed/o/facts/'" in sql
    assert not re.search(r"__[A-Z]+_(?:URI|PASSWORD)__", sql)


@needs_jq
def test_an_old_apex_is_left_alone(tmp_path):
    old = {"items": [{"statementId": 1, "resultSet": {"items": [{"status": "APEX 26.1 or later is needed"}]}}]}
    done, calls = reporting_db(tmp_path, "app", [old], "admin-password\na long enough one\n")
    assert done.returncode == 1 and "26.1" in done.stderr
    assert len([c for c in calls if c["tool"] == "curl"]) == 1


@needs_jq
def test_a_weak_report_password_is_refused_before_anything_is_sent(tmp_path):
    done, calls = reporting_db(tmp_path, "app", [], "admin-password\nshort\n")
    assert done.returncode == 1 and "Nothing was sent" in done.stderr
    assert not [c for c in calls if c["tool"] == "curl"]


def test_a_first_run_that_stopped_early_is_finished_by_the_next():
    """On 23 Dec 2026 a run with no password left the workspace unassigned, and every page was a 404."""
    sql = (ROOT / "infra" / "oci" / "reporting" / "workspace.sql").read_text()
    made, enabled, refused = (sql.index(x) for x in ("ADD_WORKSPACE(", "ENABLE_WORKSPACE(", "-20021"))
    assert made < enabled < refused
    assert sql[made:enabled].count("END IF;") == 1, "enabled on every run, not only the one that makes it"


def test_the_committed_sql_is_made_in_ci():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "./scripts/build-reporting-app.sh --check" in workflow
    built = (ROOT / "infra" / "oci" / "reporting" / "app-pages.sql").read_text()
    # A quick look, for a page changed without a rebuild; CI compares every byte.
    for title in re.findall(r"^ {4}title: (.+)$", "\n".join(_source().values()), re.MULTILINE):
        assert f"'{title}'" in built, f"run scripts/build-reporting-app.sh: {title}"


# --- opening it on the Mac (B178) -----------------------------------------------------------


def test_only_oracle_addresses_go_through_the_watchman():
    server = HTTPServer((browser_rule.HOST, 0), browser_rule.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    answers = {}
    for path in (browser_rule.PATH, "/", "/../config/agents.json"):
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        connection.request("GET", path)
        answer = connection.getresponse()
        answers[path] = (answer.status, answer.getheader("Content-Type"), answer.read().decode())
        connection.close()
    server.shutdown()
    server.server_close()
    status, kind, rule = answers.pop(browser_rule.PATH)
    assert (status, kind, rule) == (200, "application/x-ns-proxy-autoconfig", browser_rule.RULE)
    assert {a[0] for a in answers.values()} == {404}
    assert 'dnsDomainIs(host, ".oraclecloudapps.com") ? "PROXY watchman:3129" : "DIRECT"' in rule


def test_the_playbook_gives_the_mac_the_rule_once():
    plist = _plist("reporting", "browser-rule.plist.j2")
    assert plist["UserName"] == VARS["platform_user"] and plist["KeepAlive"] is True
    assert browser_rule.HOST == "127.0.0.1"
    task = _role_tasks("reporting")["Point the Wi-Fi at the browser's rule"]
    url = f"http://{browser_rule.HOST}:{browser_rule.PORT}{browser_rule.PATH}"
    assert task["ansible.builtin.command"] == f"networksetup -setautoproxyurl Wi-Fi {url}"
    assert url in task["when"][1] and "Enabled: Yes" in task["when"][1], "left alone when it is already set"
