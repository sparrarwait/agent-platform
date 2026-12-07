"""The Mac's heartbeat sender reports the truth, and fails closed when it cannot tell (B41)."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from agent_platform.host import heartbeat
from agent_platform.journal import Journal

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def write_attest(path, *, passed=True, at=NOW - timedelta(hours=6)):
    path.write_text(json.dumps({"at": at.isoformat(), "passed": passed, "checks": []}))


def test_healthy_beat(tmp_path):
    attest, db = tmp_path / "attest.json", tmp_path / "journal.db"
    write_attest(attest)
    with Journal(db) as j:
        j.append("spiffe://platform/system/heartbeat", "test.event", {})
        j.append("spiffe://platform/system/heartbeat", "test.event", {})
    beat = heartbeat.build(NOW, attest, db)
    assert beat == {"host": "mac", "at": "2026-12-07T09:00:00+00:00", "attest_passed": True, "journal_seq": 2}


@pytest.mark.parametrize(
    "setup",
    [
        lambda p: None,  # missing
        lambda p: p.write_text("not json"),
        lambda p: p.write_text("{}"),
        lambda p: write_attest(p, passed=False),
        lambda p: write_attest(p, at=NOW - timedelta(hours=30)),  # stale: nightly run stopped
        lambda p: write_attest(p, at=NOW + timedelta(hours=1)),  # from the future
        lambda p: p.write_text(json.dumps({"at": "2026-12-07T03:00:00", "passed": True})),  # no timezone
        lambda p: p.write_text(json.dumps({"at": NOW.isoformat(), "passed": "true"})),  # not a bool
    ],
    ids=["missing", "garbled", "empty", "failed", "stale", "future", "naive-time", "string-true"],
)
def test_attestation_fails_closed(tmp_path, setup):
    path = tmp_path / "attest.json"
    setup(path)
    assert heartbeat.attest_passed(path, NOW) is False


def test_missing_or_broken_journal_is_zero(tmp_path):
    """Zero, so the watchman's "went backwards" alert fires if the journal had events."""
    assert heartbeat.journal_seq(tmp_path / "missing.db") == 0
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not sqlite")
    assert heartbeat.journal_seq(broken) == 0


def test_empty_journal_is_zero(tmp_path):
    Journal(tmp_path / "j.db").close()
    assert heartbeat.journal_seq(tmp_path / "j.db") == 0


def test_body_is_small(tmp_path):
    body = heartbeat.encode(heartbeat.build(NOW, tmp_path / "a", tmp_path / "b"))
    assert len(body) < 200
    with pytest.raises(ValueError):
        heartbeat.encode({"x": "y" * 5000})


def test_refuses_non_http_urls():
    with pytest.raises(ValueError):
        heartbeat.send("file:///etc/passwd", b"{}")


def test_sends_json_to_the_receiver():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.handle_request)
    thread.start()
    status = heartbeat.send(f"http://127.0.0.1:{server.server_port}/heartbeat", b'{"host":"mac"}')
    thread.join(5)
    server.server_close()
    assert status == 204
    assert received == [{"host": "mac"}]


def test_unreachable_watchman_exits_non_zero(capsys):
    assert heartbeat.main(["--url", "http://127.0.0.1:9/heartbeat"]) == 1
    assert "not delivered" in capsys.readouterr().err


@pytest.mark.parametrize("attest_ok", [True, False])
@pytest.mark.parametrize("journal", ["present", "missing"])
def test_sender_output_is_accepted_by_the_watchman(tmp_path, attest_ok, journal):
    """Contract test: whatever the Mac sends, the watchman's strict parser accepts (B41, B45)."""
    from agent_platform import heartbeat as receiver

    attest, db = tmp_path / "attest.json", tmp_path / "journal.db"
    write_attest(attest, passed=attest_ok)
    if journal == "present":
        with Journal(db) as j:
            j.append("spiffe://platform/system/heartbeat", "test.event", {})
    hb = receiver.parse(heartbeat.encode(heartbeat.build(NOW, attest, db)))
    assert hb.host == "mac"
    assert hb.attest_passed is attest_ok
    assert hb.journal_seq == (1 if journal == "present" else 0)
    assert hb.at == NOW
