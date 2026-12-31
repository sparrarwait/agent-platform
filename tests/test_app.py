"""The one app's Today screen (B380): picked by code, and never calls an unknown thing fine."""

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import pytest

from agent_platform import pages
from agent_platform.appliance import killswitch, render
from agent_platform.host import today_page
from agent_platform.journal import Journal
from agent_platform.pages import server
from agent_platform.pages.today import Today

NOW = datetime(2026, 12, 31, 13, 0, tzinfo=UTC)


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


def test_the_app_shows_things_and_takes_no_order(tmp_path):
    door = server.AppDoor(Today(tmp_path / "status.json", lambda: 2), address="127.0.0.1", bind=0)
    threading.Thread(target=door.serve_forever, daemon=True).start()
    base, host = f"http://127.0.0.1:{door.server_address[1]}", {"Host": f"localhost:{pages.APP_PORT}"}
    try:
        for path in ("/", "/app.js", "/app.css", "/api/today"):
            with urllib.request.urlopen(urllib.request.Request(base + path, headers=host), timeout=5) as answer:
                assert "script-src 'self'" in answer.headers["Content-Security-Policy"] or path == "/api/today"
        for method, path in (("POST", "/api/today"), ("GET", "/api/mail"), ("GET", "/learning")):
            with pytest.raises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(urllib.request.Request(base + path, headers=host, method=method), timeout=5)
            assert refused.value.code == 404
    finally:
        door.shutdown()
    assert all(method == "GET" for method, _ in pages.APP_ROUTES)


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
