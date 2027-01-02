"""The one app's Today screen (B380): picked by code, and never calls an unknown thing fine."""

import json
import re
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_platform import pages
from agent_platform.appliance import killswitch, render
from agent_platform.host import loops, today_page
from agent_platform.journal import Journal
from agent_platform.learning import build as learning
from agent_platform.pages import grouping, server, signin
from agent_platform.pages.areas import Areas
from agent_platform.pages.chat import Chat
from agent_platform.pages.digest import Digests
from agent_platform.pages.roadmap import Refused, Roadmap
from agent_platform.pages.loops import Loops
from agent_platform.pages.questions import QuestionMarks
from agent_platform.pages.today import Today

NOW = datetime(2026, 12, 31, 13, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]


def answers(path):
    if path == "/api/v1/alerts":
        return {"alerts": [{"state": "firing", "labels": {"alertname": name}} for name in ("Watchdog", "MemoryPressure")]}
    return {"result": [{"value": [0, "1.5"]}]}


def nothing(path):
    raise OSError("not there")


def written(tmp_path, found, now=NOW):
    today_page.put(found, tmp_path / "status.json")
    return Today(tmp_path / "status.json", lambda: 0, now=lambda: now).view()


def card(view, title):
    return next(c for c in view["cards"] if c["title"] == title)


def test_today_is_picked_by_code_from_the_mac(tmp_path):
    with Journal(tmp_path / "journal.db") as journal:
        for actor in ("agent/news", "agent/news", "agent/ops"):  # only news may say a digest was written
            journal.append(f"spiffe://platform/{actor}", "news.digest", {"text": "words from outside"},
                           at=NOW.isoformat(timespec="microseconds"))
        journal.append("spiffe://platform/system/patching", "patching.check", {},
                       at=(NOW - timedelta(days=1)).isoformat(timespec="microseconds"))
    killswitch.set_state(tmp_path / "data.json", engaged=False)
    found = today_page.status(tmp_path / "data.json", tmp_path / "journal.db", NOW, answers)
    view = written(tmp_path, found)
    assert view["events"] == [{"time": "13:00", "words": "Weekly reading digest written (2 times)"}]
    assert "words from outside" not in json.dumps(view)
    assert card(view, "Kill switch")["value"] == "Off"
    assert card(view, "Alerts") == {"title": "Alerts", "value": "1 firing", "note": "Memory pressure", "tone": "stop"}
    assert card(view, "Claude, last 30 days")["value"] == "$1.50"


def test_what_cannot_be_read_is_unknown_not_fine(tmp_path):
    found = today_page.status(tmp_path / "no-switch", tmp_path / "no" / "journal.db", NOW, nothing)
    view = written(tmp_path, found)
    assert card(view, "Kill switch")["value"] == "ON: all stopped"  # the switch's own rule (B12)
    assert card(view, "Alerts")["value"] == card(view, "Last backup")["value"] == "Unknown"
    assert not view["events_known"]


def test_an_old_or_missing_file_reads_as_unknown(tmp_path):
    found = {"written": NOW.isoformat(), "kill": "off", "alerts": [], "claude": 1, "backup": 1, "fix_due": None, "events": []}
    for view in (written(tmp_path, found, NOW + timedelta(minutes=6)),
                 Today(tmp_path / "none.json", lambda: 0, now=lambda: NOW).view()):
        assert not view["fresh"]
        assert {card(view, t)["value"] for t in ("Kill switch", "Alerts", "Security fixes", "Last backup")} == {"Unknown"}


ADDRESS = "hub.example.ts.net"
ITEMS = [{"id": "one", "name": "One thing", "what": "What it is.", "kind": "new", "decisions": []}]
QUESTION = learning.comment_on(learning.content())["questions"][0]
ORDER = {"Origin": f"https://{ADDRESS}", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}


class Sent:
    """Stands in for the mail page's work, so the test can see what reached it."""

    def __init__(self):
        self.decided = []

    def view(self):
        return {"ready": True, "types": {}, "drafts": [], "done": []}

    def decide(self, data):
        self.decided.append(data)
        return self.view()


@pytest.fixture
def app(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "learning.html").write_text(learning.page(learning.content()))
    (tmp_path / "digests.json").write_text('{"editions": []}')
    (tmp_path / "password.json").write_text(signin.make("a long enough password"))
    mail = Sent()
    (tmp_path / "areas.json").write_text(json.dumps(grouping.areas(ROOT)))
    items, epics = grouping.grouped(ROOT)
    roadmap = Roadmap(items, tmp_path / "roadmap.json", epics=epics)
    door = server.AppDoor(Today(tmp_path / "status.json", lambda: 0), site, roadmap,
                          Digests(tmp_path / "digests.json", tmp_path / "ratings.json"), mail,
                          signin.SignIn(tmp_path / "password.json"), Loops(tmp_path / "loops.json"),
                          QuestionMarks(tmp_path / "marks.json", [QUESTION]), Areas(tmp_path / "areas.json", roadmap),
                          Chat(tmp_path / "state", tmp_path / "analyses.json", tmp_path / "pages.json"), address="127.0.0.1", bind=0)
    threading.Thread(target=door.serve_forever, daemon=True).start()

    def ask(path, data=None, **headers):
        sent = {"Host": f"localhost:{pages.APP_PORT}", **({**ORDER, **headers} if data is not None else headers)}
        request = urllib.request.Request(f"http://127.0.0.1:{door.server_address[1]}{path}",
                                         None if data is None else json.dumps(data).encode(),
                                         {k: v for k, v in sent.items() if v is not None})
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:
                return answer.status, answer.headers, answer.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    yield ask, mail
    door.shutdown()


def test_every_page_is_in_the_apps_frame_and_needs_no_second_sign_in(app):
    ask, _ = app
    for method, path in pages.APP_ROUTES:
        if method == "GET":
            status, headers, body = ask(path)
            assert status == 200, path
            assert "default-src 'none'" in headers["Content-Security-Policy"]
    for path in ("/", "/roadmap", "/digest", "/mail", "/learning", "/loops"):
        body = ask(path)[2]
        bar = body.split('class="app-nav"', 1)[1].split("</nav>", 1)[0]
        assert bar.count('aria-current="page"') == (0 if path == "/" else 1), path
        assert "localhost:8301/\">Platform home" not in body and "http://localhost:8300/#" not in body, path
    assert ask("/api/sign-in", {"password": "x"})[0] == 404


def test_no_page_of_the_app_takes_a_style_on_trust(app):
    ask, _ = app
    for path in ("/", "/roadmap", "/digest", "/mail", "/learning", "/loops"):
        _, headers, body = ask(path)
        assert "unsafe" not in headers["Content-Security-Policy"], path
        assert not re.search(r"\sstyle=[\"'$]", body), path


def test_an_order_must_come_from_the_apps_own_page(app):
    ask, _ = app
    add = {"do": "add", "rev": 0, "name": "An idea", "what": "What it is", "kind": "new", "before": None, "epic": ""}
    for wrong in ({"Sec-Fetch-Site": None}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": None}, {"Origin": "http://localhost:8304"},
                  {"Content-Type": "text/plain"}):
        assert ask("/api/change", add, **wrong)[0] == 403, wrong
    assert ask("/api/change", add)[0] == 200


def test_sending_from_the_app_asks_for_the_password_again(app):
    ask, mail = app
    draft = {"id": "d1", "sha256": "0" * 64, "say": "send"}
    assert ask("/api/decide", draft)[0] == ask("/api/decide", {**draft, "password": "wrong"})[0] == 403
    assert not mail.decided
    assert ask("/api/decide", {**draft, "password": "a long enough password"})[0] == 200
    assert ask("/api/decide", {**draft, "say": "reject"})[0] == 200  # saying no needs none
    assert mail.decided == [draft, {**draft, "say": "reject"}]


def test_each_domain_has_an_area_page_with_its_part_of_the_roadmap(app):
    """B380: a new domain file appears by itself."""
    ask, _ = app
    found = json.loads(ask("/api/areas")[2])["areas"]
    items, epics = grouping.grouped(ROOT)
    assert [a["id"] for a in found] == [h["id"] for h in epics]
    security = next(a for a in found if a["id"] == "security")
    assert security["parts"] and security["principles"] and security["planned"]
    open_items = {i["id"] for i in items if "done" not in i and i["epic"] == "security"}
    assert {i["id"] for i in security["planned"]} <= open_items
    assert [s["name"] for a in found if a["id"] == "investing" for s in a["scouts"]] == ["Crazy Dave"]


def test_the_area_pages_never_ask_on_a_timer_and_put_words_on_as_text():
    script = (server.WEB / "areas.js").read_text()
    assert "setInterval" not in script and "setTimeout" not in script and "innerHTML" not in script


def test_envoy_passes_an_order_only_from_the_apps_address():
    listener = render.front_door_listener(ADDRESS)
    routes = listener["filter_chains"][0]["filters"][1]["typed_config"]["route_config"]["virtual_hosts"][0]["routes"]
    orders = [r for r in routes if r["match"].get("headers", [{}])[0].get("string_match", {}).get("exact") == "POST"]
    assert len(orders) == 7
    assert all(r["match"]["headers"][1] == {"name": "origin", "string_match": {"exact": f"https://{ADDRESS}"}} for r in orders)


def test_the_app_is_only_behind_the_sign_in(tmp_path):
    """No address of its own on the Mac: the front door is the one way to it (B365)."""
    assert pages.APP_PORT not in [port for port, _ in pages.DOORS.values()]
    listener = render.front_door_listener("hub.example.ts.net")
    routes = listener["filter_chains"][0]["filters"][1]["typed_config"]["route_config"]["virtual_hosts"][0]["routes"]
    app = [r for r in routes if r["route"]["cluster"] == "pages_app"]
    assert len(app) == len(pages.APP_ROUTES) and not any("typed_per_filter_config" in r for r in app)


def test_the_page_never_asks_on_a_timer():
    """Asking would count as use, and the sign-in would never end after 15 minutes unused."""
    script = (server.WEB / "app.js").read_text()
    assert "setInterval" not in script and "innerHTML" not in script
    assert script.count("read()") == 3  # the function, coming back to the app, and opening it
    assert 'addEventListener("click", read)' in script  # and Refresh


def checked(tmp_path, began, checks=(), at=NOW):
    measures = [{"id": "backups", "what": "The nightly copy", "protects": "Recovery", "runs": "nightly", "loop": "closed", "bar": "Copied"},
                {"id": "models", "what": "Newer models", "protects": "Usefulness", "runs": "monthly", "loop": "half", "bar": "When you say",
                 "waits": "you", "next": "not shown"}]
    today_page.put(loops.page(measures, {"below": {}, "missing": {}, "open": {}, **began}, checks, at), tmp_path / "loops.json")
    return Loops(tmp_path / "loops.json", now=lambda: NOW)


def test_the_loops_page_shows_what_is_below_what_recovered_and_what_is_yours(tmp_path):
    week, month = (NOW - timedelta(days=8)).date().isoformat(), (NOW - timedelta(days=40)).isoformat()
    fixed = [((NOW - timedelta(days=3)).isoformat(), {"recovered": {"backups": 4, "gone": 1}}), (month, {"recovered": {"backups": 9}})]
    held = checked(tmp_path, {"below": {"backups": week}}, fixed)
    view = held.view()
    assert view["below"] == [{"what": "The nightly copy", "days": 8, "late": True}]
    assert [(f["what"], f["days"]) for f in view["recovered"]] == [("The nightly copy", 4)]  # not last month's, nor one no longer listed
    assert view["yours"] == ["Newer models"] and view["counts"] == {"Closed": 1, "Half": 1, "Open": 0}
    assert "not shown" not in json.dumps(view)
    assert held.card()["value"] == "1 overdue" and held.card()["go"] == "/loops"
    assert checked(tmp_path, {"below": {"backups": NOW.date().isoformat()}}).card()["value"] == "Acted on"


def test_a_loop_check_that_is_old_or_missing_reads_as_unknown(tmp_path):
    for held in (Loops(tmp_path / "none.json", now=lambda: NOW), checked(tmp_path, {}, at=NOW - timedelta(days=4))):
        assert held.view() == {"fresh": False} and held.card()["value"] == "Unknown"
    (tmp_path / "loops.json").write_text('{"written": "%s", "measures": "words"}' % NOW.isoformat())
    assert Loops(tmp_path / "loops.json", now=lambda: NOW).view() == {"fresh": False}


def test_today_has_the_loops_card(tmp_path):
    held = checked(tmp_path, {})
    view = Today(tmp_path / "none.json", lambda: 0, now=lambda: NOW, loops=held.card).view()
    assert card(view, "Improvement loops")["value"] == "Acted on"


def test_the_loops_page_never_asks_on_a_timer_and_writes_only_text():
    script = (server.WEB / "loops.js").read_text()
    assert "setInterval" not in script and "innerHTML" not in script and "POST" not in script


def test_a_mark_made_on_one_device_is_there_on_the_next(app, tmp_path):
    ask, _ = app
    assert json.loads(ask("/api/marks")[2]) == {"broken": False, "marks": {}}
    assert json.loads(ask("/api/marks", {"question": QUESTION, "said": "wrong"})[2])["marks"] == {QUESTION: "wrong"}
    assert json.loads(ask("/api/marks")[2])["marks"] == {QUESTION: "wrong"}
    again = QuestionMarks(tmp_path / "marks.json", [QUESTION])  # the service starts again
    assert again.view()["marks"] == {QUESTION: "wrong"}
    assert QuestionMarks(tmp_path / "marks.json", ["rewritten"]).view()["marks"] == {}
    assert json.loads(ask("/api/marks", {"question": QUESTION, "said": None})[2])["marks"] == {}


def test_only_a_mark_on_a_real_question_is_kept(app, tmp_path):
    ask, _ = app
    for wrong in ({"question": "made up", "said": "right"}, {"question": QUESTION, "said": "maybe"}, {"question": [QUESTION], "said": "right"},
                  {"question": None, "said": "right"}, {"question": QUESTION}, {"question": QUESTION, "said": "right", "note": "words"}):
        assert ask("/api/marks", wrong)[0] == 400, wrong
    assert ask("/api/marks", {"question": QUESTION, "said": "right"}, Origin=None)[0] == 403
    assert not (tmp_path / "marks.json").exists()


def test_a_damaged_file_of_marks_is_left_alone(tmp_path):
    file = tmp_path / "marks.json"
    for damaged in ("{", '{"version": 1, "marks": {"q": {"said": "maybe"}}}', '{"version": 1, "marks": []}'):
        file.write_text(damaged)
        marks = QuestionMarks(file, ["q"])
        assert marks.view() == {"broken": True, "marks": {}}
        with pytest.raises(Refused):
            marks.mark({"question": "q", "said": "right"})
        assert file.read_text() == damaged


def test_the_app_and_the_page_name_a_question_the_same_way():
    data = learning.content()
    assert "key=(g,x)=>g.id+'|'+x.q" in learning.page(data)
    questions = learning.comment_on(data)["questions"]
    assert len(set(questions)) == len(questions) > 100
