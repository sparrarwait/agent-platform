"""The watchman's dead-man's switch: validation, alert state machine and HTTP edge."""

from __future__ import annotations

import http.client
import json
import threading
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer

import pytest

from agent_platform.heartbeat import (
    MAX_BODY,
    Heartbeat,
    InvalidHeartbeat,
    Monitor,
    make_handler,
    parse,
)

AT = "2026-12-06T22:00:00Z"


def body(**overrides) -> bytes:
    data = {"host": "mac", "at": AT, "attest_passed": True, "journal_seq": 10}
    data.update(overrides)
    return json.dumps(data).encode()


def hb(seq: int = 10, attest: bool = True) -> Heartbeat:
    return Heartbeat("mac", datetime(2026, 12, 6, tzinfo=UTC), attest, seq)


# --- validation -------------------------------------------------------------


def test_parses_a_valid_heartbeat():
    parsed = parse(body())
    assert (
        parsed.host == "mac"
        and parsed.journal_seq == 10
        and parsed.attest_passed is True
    )
    assert parsed.at.tzinfo is not None


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        body(host="laptop"),
        body(attest_passed="yes"),
        body(journal_seq=-1),
        body(journal_seq=True),
        body(journal_seq=1.5),
        body(at="yesterday"),
        body(at="2026-12-06T22:00:00"),  # no timezone
        json.dumps(
            {"host": "mac", "at": AT, "attest_passed": True}
        ).encode(),  # missing field
        body(extra="field"),
        body(alerting_down="prometheus"),
        body(alerting_down=["grafana"]),
        body(alerting_down=[["prometheus"]]),
        body(alerting_down=None),
        b"x" * (MAX_BODY + 1),
    ],
)
def test_rejects_anything_unexpected(raw):
    with pytest.raises(InvalidHeartbeat):
        parse(raw)


# --- alert state machine ------------------------------------------------------


def test_silence_alerts_once_then_recovers_once():
    m = Monitor(silence_after=300, started=0)
    assert m.receive(hb(), now=0) == []
    assert m.tick(now=299) == []
    first = m.tick(now=300)
    assert len(first) == 1 and "no heartbeat" in first[0]
    assert m.tick(now=600) == [], "must not repeat while still silent"
    recovered = m.receive(hb(11), now=601)
    assert recovered == ["RECOVERED: Mac heartbeat resumed."]


def test_silence_from_start_when_nothing_ever_arrives():
    m = Monitor(silence_after=300, started=100)
    assert m.tick(now=399) == []
    assert len(m.tick(now=400)) == 1


def test_failed_attestation_alerts_on_change_only():
    m = Monitor(silence_after=300, started=0)
    assert len(m.receive(hb(1, attest=False), now=1)) == 1
    assert m.receive(hb(2, attest=False), now=2) == []
    assert m.receive(hb(3, attest=True), now=3) == [
        "RECOVERED: Mac attestation is passing again."
    ]


def test_journal_going_backwards_alerts_once_and_recovers_when_caught_up():
    m = Monitor(silence_after=300, started=0)
    m.receive(hb(100), now=1)
    alert = m.receive(hb(90), now=2)
    assert len(alert) == 1 and "backwards" in alert[0]
    assert m.receive(hb(95), now=3) == [], "still behind: no repeat"
    assert m.receive(hb(100), now=4) == ["RECOVERED: journal sequence has caught up."]
    assert m.max_seq == 100


def test_equal_sequence_is_not_backwards():
    m = Monitor(silence_after=300, started=0)
    m.receive(hb(5), now=1)
    assert m.receive(hb(5), now=2) == []


def alerting(*down: str, seq: int = 10) -> Heartbeat:
    return Heartbeat("mac", datetime(2026, 12, 6, tzinfo=UTC), True, seq, down)


def test_alerting_down_for_5_minutes_alerts_once_then_recovers_once():
    """B142: on 22 Dec 2026 Prometheus and Alertmanager stayed down and nothing said so."""
    m = Monitor(silence_after=300, started=0)
    assert m.receive(alerting(), now=0) == []
    assert m.receive(alerting("prometheus", "alertmanager"), now=60) == []
    assert m.receive(alerting("prometheus", "alertmanager"), now=359) == []
    alert = m.receive(alerting("prometheus", "alertmanager"), now=360)
    assert alert == [
        "ALERT: the Mac can't send its own alerts. Not working: Prometheus and Alertmanager."
    ]
    assert m.receive(alerting("prometheus"), now=420) == [], "no repeat"
    assert m.receive(alerting(), now=480) == ["RECOVERED: the Mac's own alerting works again."]


def test_a_short_alerting_restart_is_not_reported():
    m = Monitor(silence_after=300, started=0)
    m.receive(alerting("prometheus"), now=60)
    assert m.receive(alerting(), now=120) == []
    assert m.receive(alerting("prometheus"), now=400) == [], "the wait starts again"


def test_alerting_gets_the_full_wait_again_after_the_mac_restarts():
    m = Monitor(silence_after=300, started=0)
    m.receive(alerting("prometheus"), now=60)
    assert len(m.tick(now=400)) == 1
    assert m.receive(alerting("prometheus"), now=700) == ["RECOVERED: Mac heartbeat resumed."]
    assert len(m.receive(alerting("prometheus"), now=1000)) == 1


def test_a_beat_that_does_not_mention_alerting_changes_nothing():
    m = Monitor(silence_after=300, started=0)
    assert parse(body()).alerting_down is None
    m.receive(alerting("prometheus"), now=0)
    assert m.receive(hb(), now=200) == []
    assert len(m.receive(alerting("prometheus"), now=300)) == 1
    assert m.receive(hb(), now=360) == [], "not a recovery"


# --- HTTP edge ----------------------------------------------------------------


@pytest.fixture
def server():
    sent: list[str] = []
    clock = {"now": 0.0}
    monitor = Monitor(silence_after=300, started=0)
    srv = ThreadingHTTPServer(
        ("127.0.0.1", 0), make_handler(monitor, sent.append, lambda: clock["now"])
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv.server_address[1], sent, monitor
    srv.shutdown()


def request(
    port: int, method: str, path: str, payload: bytes = b"", length: str | None = None
):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Length": length if length is not None else str(len(payload))}
    conn.request(method, path, body=payload, headers=headers)
    status = conn.getresponse().status
    conn.close()
    return status


def test_http_accepts_valid_and_alerts_on_failed_attestation(server):
    port, sent, _ = server
    assert request(port, "POST", "/heartbeat", body()) == 204
    assert (
        request(port, "POST", "/heartbeat", body(attest_passed=False, journal_seq=11))
        == 204
    )
    assert len(sent) == 1 and "attestation failed" in sent[0]


def test_http_rejects_bad_requests(server):
    port, sent, monitor = server
    assert request(port, "POST", "/heartbeat", b"{}") == 400
    assert request(port, "POST", "/other", body()) == 404
    assert request(port, "GET", "/heartbeat") == 405
    assert request(port, "POST", "/heartbeat", b"", length=str(MAX_BODY + 1)) == 413
    assert monitor.last_seen is None, "rejected requests must not count as heartbeats"
    assert sent == []


def test_telegram_token_with_unexpected_characters_is_refused():
    from agent_platform.heartbeat import telegram_sender

    with pytest.raises(ValueError):
        telegram_sender("123:abc/../evil", "1")
    telegram_sender("123456:AA-bb_CC", "1")  # a normal token shape is accepted


def test_telegram_uses_verified_tls(monkeypatch):
    import ssl

    from agent_platform import heartbeat

    seen = {}

    class FakeConn:
        def __init__(self, host, timeout, context):
            seen.update(host=host, context=context)

        def request(self, *a, **k):
            raise OSError("offline")

        def close(self):
            pass

    monkeypatch.setattr(heartbeat.http.client, "HTTPSConnection", FakeConn)
    heartbeat.telegram_sender("123:abc", "1")("hello")  # failure is logged, not raised
    assert seen["host"] == "api.telegram.org"
    assert seen["context"].verify_mode == ssl.CERT_REQUIRED
    assert seen["context"].check_hostname is True


def test_a_restart_does_not_forget_how_far_the_journal_had_got(tmp_path):
    kept = tmp_path / "journal-seq"
    Monitor(300, 0, state=kept).receive(parse(body(journal_seq=10)), 1)
    alerts = Monitor(300, 0, state=kept).receive(parse(body(journal_seq=4)), 2)
    assert any("went backwards" in a for a in alerts)
