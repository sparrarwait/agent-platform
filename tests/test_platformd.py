"""The Mac's platform services for agents (decisions B48, B104, B150)."""

from __future__ import annotations

import http.client
import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform import platformd
from agent_platform.appliance.trust import write_trust_dir
from agent_platform.identity.ca import Issuer, SoftwareSigner
from agent_platform.identity.registry import load
from agent_platform.identity.requests import sign_request
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
_loaded = load()
REGISTRY = replace(_loaded, agents={n: replace(a, live=True) for n, a in _loaded.agents.items()})  # all switched on


class Caller:
    """An agent with its own certificate, signing its requests."""

    def __init__(self, issuer: Issuer, name: str) -> None:
        self.key = ec.generate_private_key(ec.SECP384R1())
        self.cert = issuer.issue(name, self.key.public_key(), NOW)

    def sign(self, method: str, target: str, body: bytes) -> str:
        return sign_request(self.key, self.cert, method, target, body, NOW)


@pytest.fixture
def service(tmp_path):
    root = SoftwareSigner(ec.generate_private_key(ec.SECP256R1()))  # like the Secure Enclave's
    issuer = Issuer.start(root, REGISTRY, NOW)
    write_trust_dir(issuer, root.public_key(), tmp_path / "trust", NOW)
    (tmp_path / "root.pub").write_bytes(root.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    switch = tmp_path / "state" / "data.json"
    switch.parent.mkdir()
    switch.write_text('{"engaged": false}')
    registry = tmp_path / "agents.yaml"  # with every agent switched on, like REGISTRY
    listed = yaml.safe_load((ROOT / "config" / "agents.yaml").read_text())
    for agent in listed["agents"]:
        agent["live"] = True
        if agent["name"] == "news":
            agent["services"] = ["journal-own"]
    registry.write_text(yaml.safe_dump(listed))
    s = platformd.Service(tmp_path / "trust", tmp_path / "root.pub", registry, tmp_path / "journal.db", switch,
                          clock=lambda: NOW)
    s.issuer, s.notes, s.lines = issuer, [], []
    s.note = lambda title, text, agent, now: s.notes.append((title, text, agent))
    s.log = s.lines.append
    return s


def ask(service, caller, method, target, body=None):
    data = b"" if body is None else json.dumps(body).encode()
    return service.handle(method, target, data, caller.sign(method, target, data))


def refused(service, caller, method, target, body=None) -> int:
    with pytest.raises(platformd.Refused) as caught:
        ask(service, caller, method, target, body)
    return caught.value.status


@pytest.fixture
def ops(service):
    return Caller(service.issuer, "ops")


EVENTS = "/platform/journal/events"


def test_an_agent_writes_and_reads_back_its_own_events(service, ops):
    assert ask(service, ops, "POST", EVENTS, {"kind": "ops.digest", "payload": {"text": "All well."}}) == {"seq": 1}
    ask(service, ops, "POST", EVENTS, {"kind": "ops.drift", "payload": {}})
    got = ask(service, ops, "GET", f"{EVENTS}?kind=ops.digest")
    [event] = got["events"]
    assert (event["actor"], event["payload"], got["left_out"]) == ("spiffe://platform/agent/ops", {"text": "All well."}, 0)
    assert json.loads(service.lines[0])["text"] == "All well.", "the log line is what Grafana shows"


@pytest.mark.parametrize("kind", ["order.placed", "killswitch.engaged", "opsx.note", "ops", None, 3])
def test_an_agent_can_only_write_its_own_kinds(service, ops, kind):
    assert refused(service, ops, "POST", EVENTS, {"kind": kind, "payload": {}}) == 403


def test_a_payload_cannot_pass_itself_off_as_another_event(service, ops):
    for key in ("at", "agent", "kind", "seq"):
        assert refused(service, ops, "POST", EVENTS, {"kind": "ops.digest", "payload": {key: "x"}}) == 400


def test_reading_is_bounded_and_says_what_it_left_out(service, ops):
    with Journal(service.journal) as journal:
        for i in range(30):
            journal.append("spiffe://platform/agent/ops", "ops.digest", {"n": i}, at=(NOW - timedelta(hours=30 - i)).isoformat())
    got = ask(service, ops, "GET", f"{EVENTS}?kind=ops.digest&limit=5")
    assert [e["payload"]["n"] for e in got["events"]] == [25, 26, 27, 28, 29] and got["left_out"] == 25
    since = (NOW - timedelta(hours=3)).isoformat().replace("+", "%2B")
    assert len(ask(service, ops, "GET", f"{EVENTS}?since={since}")["events"]) == 3
    assert refused(service, ops, "GET", f"{EVENTS}?since=2026-12-22") == 400
    assert refused(service, ops, "GET", f"{EVENTS}?limit=lots") == 400


def test_execution_may_record_runs_and_reconciliations_but_no_orders(service):
    """B161. Its key can't place orders until M2, so nothing may claim that it did."""
    execution = Caller(service.issuer, "execution")
    for kind in ("investment.run", "reconcile.clean", "reconcile.halted", "execution.note"):
        assert ask(service, execution, "POST", EVENTS, {"kind": kind, "payload": {}})["seq"]
    for kind in ("order.intended", "order.submitted", "order.resolved", "killswitch.engaged", "ops.digest", "investment.runs"):
        assert refused(service, execution, "POST", EVENTS, {"kind": kind, "payload": {}}) == 403
    assert refused(service, execution, "POST", "/platform/notes", {"title": "a", "text": "b"}) == 403
    assert refused(service, Caller(service.issuer, "ops"), "POST", EVENTS, {"kind": "reconcile.clean", "payload": {}}) == 403


def test_paging_from_the_oldest_event_misses_none(service, ops, monkeypatch):
    with Journal(service.journal) as journal:
        for i in range(30):
            journal.append("spiffe://platform/agent/ops", "ops.digest", {"n": i, "text": "x" * 100})
    monkeypatch.setattr(platformd, "MAX_ANSWER", 2_000)  # cuts pages shorter than the limit asked for
    after, seen = 0, []
    while True:
        got = ask(service, ops, "GET", f"{EVENTS}?kind=ops.digest&limit=12&after={after}")
        seen += [e["payload"]["n"] for e in got["events"]]
        after = got["events"][-1]["seq"]
        if not got["left_out"]:
            break
    assert seen == list(range(30))
    assert refused(service, ops, "GET", f"{EVENTS}?after=lots") == 400


def test_a_request_needs_a_fresh_signature_from_a_real_agent(service, ops):
    body = b'{"title": "a", "text": "b"}'
    signature = ops.sign("POST", "/platform/notes", body)
    for bad in (None, "{}", ops.sign("POST", EVENTS, body), ops.sign("POST", "/platform/notes", b"other")):
        with pytest.raises(platformd.Refused) as caught:
            service.handle("POST", "/platform/notes", body, bad)
        assert caught.value.status == 401
    stranger = Caller(Issuer.start(SoftwareSigner(), REGISTRY, NOW), "ops")
    assert refused(service, stranger, "GET", EVENTS) == 401
    service.handle("POST", "/platform/notes", body, signature)
    with pytest.raises(platformd.Refused, match="replayed"):  # also after the trust set is read again
        service.handle("POST", "/platform/notes", body, signature)
    assert len(service.notes) == 1


def test_an_agent_with_its_own_journal_only_sees_nothing_else(service, ops):
    """B166. An agent that reads the web has no business with orders, alerts or other agents' notes."""
    news = Caller(service.issuer, "news")
    ask(service, ops, "POST", EVENTS, {"kind": "ops.digest", "payload": {"text": "private"}})
    ask(service, news, "POST", EVENTS, {"kind": "news.claim", "payload": {"claim": "c"}})
    assert [e["kind"] for e in ask(service, news, "GET", f"{EVENTS}?kind=news.claim")["events"]] == ["news.claim"]
    for query in ("", "?kind=ops.digest", "?kind=newsletter.sent", "?kind=", "?kind=news.claim&kind=ops.digest"):
        assert refused(service, news, "GET", EVENTS + query) == 403
    assert refused(service, news, "POST", EVENTS, {"kind": "ops.digest", "payload": {}}) == 403


@pytest.mark.parametrize("name", ["newsletter", "research"])
def test_agents_without_the_service_are_refused_even_past_opa(service, name):
    caller = Caller(service.issuer, name)
    assert refused(service, caller, "GET", EVENTS) == 403
    assert refused(service, caller, "POST", "/platform/killswitch/engage", {"alert": "X", "reason": "y"}) == 403
    assert json.loads(service.killswitch_file.read_text()) == {"engaged": False}


def test_an_agent_that_is_switched_off_is_refused_with_a_good_certificate(service):
    """B165. Not 403, which is what an agent without the service gets."""
    assert refused(service, Caller(service.issuer, "research"), "GET", EVENTS) == 403
    service.registry_path = ROOT / "config" / "agents.yaml"
    off = next(n for n, a in _loaded.agents.items() if not a.live)
    assert refused(service, Caller(service.issuer, off), "GET", EVENTS) == 401


def test_engaging_the_kill_switch_records_and_tells(service, ops):
    done = ask(service, ops, "POST", "/platform/killswitch/engage", {"alert": "ClaudeSpendHigh", "reason": "Money."})
    assert done == {"engaged": True, "seq": 1, "told": True}
    assert json.loads(service.killswitch_file.read_text()) == {"engaged": True, "by": "ops"}
    assert "Money." in service.notes[0][1]
    with Journal(service.journal) as journal:
        [event] = journal.events(kind="killswitch.engaged")
    assert event.payload == {"alert": "ClaudeSpendHigh", "reason": "Money."}


def test_the_switch_is_engaged_even_if_nothing_can_be_recorded_or_sent(service, ops, tmp_path):
    service.journal = tmp_path  # a directory: SQLite can't open it

    def no_telegram(*_):
        raise platformd.Refused(502, "no Alertmanager")

    service.note = no_telegram
    done = ask(service, ops, "POST", "/platform/killswitch/engage", {"alert": "X", "reason": "y"})
    assert done["engaged"] is True and done["told"] is False and "journal_error" in done
    assert json.loads(service.killswitch_file.read_text())["engaged"] is True


@pytest.mark.parametrize("path", ["/platform/killswitch/disengage", "/platform/killswitch/off", "/platform/killswitch"])
def test_nothing_turns_the_kill_switch_off(service, ops, path):
    ask(service, ops, "POST", "/platform/killswitch/engage", {"alert": "X", "reason": "y"})
    for method in ("POST", "GET", "DELETE", "PUT"):
        assert refused(service, ops, method, path, {"engaged": False}) == 404
    ask(service, ops, "POST", "/platform/killswitch/engage", {"alert": "X", "reason": "y", "engaged": False})
    assert json.loads(service.killswitch_file.read_text())["engaged"] is True


def test_notes_are_limited(service, ops):
    for _ in range(platformd.LIMITS["notes"][0]):
        ask(service, ops, "POST", "/platform/notes", {"title": "t", "text": "x"})
    assert refused(service, ops, "POST", "/platform/notes", {"title": "t", "text": "x"}) == 429
    assert refused(service, ops, "POST", "/platform/notes", {"title": "t", "text": "x" * 5000}) == 400


def test_over_http(service, ops):
    server = ThreadingHTTPServer(("127.0.0.1", 0), platformd.make_handler(service))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def send(method, path, body=b"", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    try:
        assert send("GET", EVENTS)[0] == 401
        assert send("GET", EVENTS, headers={"X-Agent-Signature": ops.sign("GET", EVENTS, b"")})[0] == 200
        assert send("POST", EVENTS, headers={"Content-Length": str(platformd.MAX_BODY + 1)})[0] == 413
        assert send("POST", EVENTS, headers={"Content-Length": "-1"})[0] == 413
        service.handle = lambda *a: 1 / 0
        assert send("GET", EVENTS) == (500, {"error": "internal error"})
    finally:
        server.shutdown()
        server.server_close()
