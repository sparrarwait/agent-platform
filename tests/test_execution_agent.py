"""The execution agent's daily run against Trading 212 demo (decisions B160, B161): the tunnel
through the gateway, the journal through platformd, its container, and the Mac's side of it."""

from __future__ import annotations

import io
import json
import socket
import ssl
import threading
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform import platformd
from agent_platform.agents import appliance as appliance_mod
from agent_platform.agents import tunnel
from agent_platform.agents.appliance import Appliance, ApplianceError, Identity
from agent_platform.agents.execution import __main__ as agent
from agent_platform.agents.journal import RemoteJournal
from agent_platform.appliance.trust import write_trust_dir
from agent_platform.host import images
from agent_platform.identity.agentcerts import AgentCertificates
from agent_platform.identity.ca import Issuer, SoftwareSigner
from agent_platform.identity.registry import load
from agent_platform.investment import daily
from agent_platform.investment.orderguard import EXECUTION
from agent_platform.journal import Journal, JournalError

ROOT = Path(__file__).resolve().parent.parent
_loaded = load()
REGISTRY = replace(_loaded, agents={n: replace(a, live=True) for n, a in _loaded.agents.items()})
DEMO = "demo.trading212.com"
PEM = serialization.Encoding.PEM


# --- a gateway and a broker to talk to -----------------------------------------------------------


def _self_signed(directory: Path, host: str) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, host)])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True).sign(key, hashes.SHA256()))
    path = directory / f"{host}.pem"
    path.write_bytes(cert.public_bytes(PEM) + key.private_bytes(
        PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return path


class Broker(BaseHTTPRequestHandler):
    """Trading 212 demo's answers, over its own TLS."""

    protocol_version = "HTTP/1.1"
    answers: dict[str, object] = {}
    seen: list[tuple[str, str]] = []

    def do_GET(self):  # noqa: N802
        self.seen.append((self.path, self.headers["Authorization"]))
        body = json.dumps(self.answers[self.path]).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")  # as real servers do, because the agent asks for it
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _relay(src, dst):
    with suppress(OSError):
        while data := src.recv(65536):
            dst.sendall(data)
    with suppress(OSError):
        dst.shutdown(socket.SHUT_WR)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The issuer, platformd, a gateway that takes only agents' certificates, and a broker behind it."""
    signer, now = SoftwareSigner(ec.generate_private_key(ec.SECP256R1())), datetime.now(UTC)
    issuer = Issuer.start(signer, REGISTRY, now)
    trust = write_trust_dir(issuer, signer.public_key(), tmp_path / "trust", now)
    (tmp_path / "root.pub").write_bytes(signer.public_key().public_bytes(
        PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    for part in ("request", "issued"):
        (tmp_path / "agents" / "execution" / "identity" / part).mkdir(parents=True)
    registry = tmp_path / "agents.yaml"
    registry.write_text((ROOT / "config" / "agents.yaml").read_text().replace("live: false", "live: true"))
    service = platformd.Service(tmp_path / "trust", tmp_path / "root.pub", registry, tmp_path / "journal.db",
                                tmp_path / "ks.json", log=lambda line: None)

    broker = HTTPServer(("127.0.0.1", 0), type("B", (Broker,), {"seen": [], "answers": {
        "/api/v0/equity/account/summary": {"currency": "GBP", "id": 1, "totalValue": 50000.12,
                                           "cash": {"availableToTrade": 50000.12, "inPies": 0, "reservedForOrders": 0}},
        "/api/v0/equity/positions": [], "/api/v0/equity/orders": []}}))
    pair = _self_signed(tmp_path, DEMO)
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.minimum_version = ssl.TLSVersion.TLSv1_2
    server_tls.load_cert_chain(pair)
    broker.socket = server_tls.wrap_socket(broker.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=broker.serve_forever, daemon=True).start()

    outer = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    outer.minimum_version = ssl.TLSVersion.TLSv1_3
    outer.load_cert_chain(trust / "appliance.pem", trust / "appliance.key")
    outer.load_verify_locations(trust / "intermediate.pem")
    outer.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    outer.verify_mode = ssl.CERT_REQUIRED
    listener = socket.create_server(("127.0.0.1", 0))
    state = type("World", (), {})()
    state.engaged, state.connects, state.broker = False, [], broker.RequestHandlerClass

    def gateway():
        while True:
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            with suppress(OSError):
                conn = outer.wrap_socket(raw, server_side=True)
                head = b""
                while b"\r\n\r\n" not in head:
                    head += conn.recv(1)
                target = head.split()[1].decode()
                state.connects.append(target)
                if state.engaged or target != f"{DEMO}:443":
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\ncontent-length: 0\r\n\r\n")
                    conn.close()
                    continue
                conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                up = socket.create_connection(broker.server_address)
                threading.Thread(target=_relay, args=(conn, up), daemon=True).start()
                threading.Thread(target=_relay, args=(up, conn), daemon=True).start()

    threading.Thread(target=gateway, daemon=True).start()

    def call(self, port, method, target, body=None, *, signed=False, timeout=30):
        """What Envoy's service listener does: OPA's kill switch, then platformd."""
        if state.engaged:
            raise ApplianceError("refused", 403)
        data = b"" if body is None else json.dumps(body).encode()
        cert, _ = self.identity.current()
        signature = appliance_mod.sign_request(self.identity.key, cert, method, target, data, datetime.now(UTC))
        try:
            return service.handle(method, target, data, signature)
        except platformd.Refused as exc:
            raise ApplianceError(exc.reason, exc.status) from exc

    monkeypatch.setattr(Appliance, "call", call)
    real = tunnel.request
    trusted = ssl.create_default_context(cafile=str(pair))
    monkeypatch.setattr(tunnel, "ENVOY", "127.0.0.1")
    monkeypatch.setattr(tunnel, "request", lambda *a, **k: real(
        *a, **{"port": listener.getsockname()[1], "context": trusted, **k}))
    monkeypatch.setattr("agent_platform.investment.trading212.MIN_INTERVAL", dict.fromkeys(
        ("summary", "positions", "orders", "history", "market", "instruments"), 0))

    def wait(self, seconds, sleep=None):
        AgentCertificates(tmp_path / "agents").refresh(issuer, datetime.now(UTC))
        self.current()

    monkeypatch.setattr(Identity, "wait", wait)
    (tmp_path / "t212.json").write_text('{"api_key": "demo-key-1", "api_secret": "demo-secret-1"}')
    state.args = ["--identity", str(tmp_path / "agents" / "execution" / "identity"), "--secret", str(tmp_path / "t212.json"),
                  "--registry", str(ROOT / "config" / "agents.yaml")]
    state.journal, state.service, state.tmp = tmp_path / "journal.db", service, tmp_path

    def identity():
        me = Identity(tmp_path / "agents" / "execution" / "identity", scratch=tmp_path)
        me.wait(0)
        return me

    state.identity = identity
    yield state
    listener.close()
    broker.shutdown()
    broker.server_close()


def kinds(world) -> list[str]:
    with Journal(world.journal) as j:
        j.verify()
        return [e.kind for e in j.events()]


# --- one run -------------------------------------------------------------------------------------


def test_a_run_reads_the_account_through_the_tunnel_and_journals_it(world):
    assert agent.main(world.args) == 0
    assert kinds(world) == ["reconcile.clean", "investment.run"]
    assert set(world.connects) == {f"{DEMO}:443"}
    assert {path for path, _ in world.broker.seen} == set(world.broker.answers)
    assert all(auth.startswith("Basic ") for _, auth in world.broker.seen)
    with Journal(world.journal) as j:
        clean, run = j.events()
    assert clean.payload["cash"] == "50000.12" and clean.payload["baseline"] is True
    assert run.payload["outcome"] == "ok" and run.payload["orders"] == [] and run.actor == EXECUTION
    assert "demo-secret-1" not in json.dumps([clean.payload, run.payload])
    # The next day's run compares with the first one, read back through platformd.
    assert agent.main(world.args) == 0
    with Journal(world.journal) as j:
        assert [e.payload["baseline"] for e in j.events(kind="reconcile.clean")] == [True, False]


def test_a_changed_account_halts_and_says_why(world):
    assert agent.main(world.args) == 0
    world.broker.answers["/api/v0/equity/positions"] = [{"instrument": {"ticker": "VUSA_EQ"}, "quantity": 1.5}]
    assert agent.main(world.args) == 2
    assert kinds(world)[-2:] == ["reconcile.halted", "investment.run"]


def test_the_kill_switch_stops_it_before_trading_212_is_asked_anything(world):
    world.engaged = True
    assert agent.main(world.args) == agent.REFUSED
    assert world.connects == [] and world.broker.seen == [] and not world.journal.exists()


def test_a_missing_key_halts_and_is_journalled(world):
    (world.tmp / "t212.json").unlink()
    assert agent.main(world.args) == 2
    assert kinds(world) == ["investment.run"]


# --- the tunnel ----------------------------------------------------------------------------------


def test_the_gateway_refusing_a_host_is_an_error_with_its_status(world):
    with pytest.raises(ApplianceError) as caught:
        tunnel.request(world.identity(), "live.trading212.com", "GET", "/", {}, None)
    assert caught.value.status == 403 and world.broker.seen == []


def test_the_host_itself_must_prove_who_it_is(world):
    """Whoever sits in the middle, Envoy or the watchman's proxy, can't answer for the broker."""
    with pytest.raises(ssl.SSLCertVerificationError):
        tunnel.request(world.identity(), DEMO, "GET", "/api/v0/equity/orders", {"Authorization": "x"}, None,
                       context=ssl.create_default_context())
    assert world.broker.seen == [], "the key never left"


def test_a_big_answer_arrives_whole(world):
    path = "/api/v0/equity/orders"
    world.broker.answers[path] = ["x" * 1000] * 500
    status, body = tunnel.request(world.identity(), DEMO, "GET", path, {"Authorization": "x"}, None)
    assert status == 200 and json.loads(body) == world.broker.answers[path]


def test_the_agents_transport_goes_to_the_demo_host_only(world):
    send = agent.demo_transport(world.identity())
    with pytest.raises(agent.VenueError, match="outside"):
        send("GET", "https://live.trading212.com/api/v0/equity/orders", {}, None)
    assert world.connects == []


# --- the journal, from inside the container ---------------------------------------------------------


def test_the_remote_journal_reads_everything_and_writes_as_itself_only(world, monkeypatch):
    with Journal(world.journal) as j:
        for n in range(450):
            j.append(EXECUTION, "reconcile.clean", {"n": n})
    remote = RemoteJournal(Appliance(world.identity()), EXECUTION)
    assert [e.payload["n"] for e in remote.events(kind="reconcile.clean")] == list(range(450))
    assert [e.payload["n"] for e in remote.events(since=448)] == [448, 449]
    with pytest.raises(JournalError, match="cannot write as"):
        remote.append("spiffe://platform/system/operator", "investment.run", {})
    monkeypatch.setattr(remote, "_page", lambda after, kind: ([], 3))
    with pytest.raises(JournalError, match="left events out"):
        list(remote.events())


# --- the container ---------------------------------------------------------------------------------


def test_the_execution_container_is_locked_down_and_runs_once():
    services = yaml.safe_load((ROOT / "mac" / "agents" / "compose.yaml").read_text())["services"]
    service, ops = services["execution"], services["ops"]
    for key in ("image", "user", "networks", "read_only", "security_opt", "cap_drop", "tmpfs", "pids_limit"):
        assert service[key] == ops[key], key
    assert service["mem_limit"] == "256m"
    assert service["read_only"] is True and service["cap_drop"] == ["ALL"] and service["networks"] == ["agents"]
    assert "ports" not in service and "env_file" not in service and "docker.sock" not in str(service)
    assert [v for v in service["volumes"] if not v.endswith(":ro")] == ["./execution/identity/request:/identity/request"]
    assert [n for n, s in services.items() if "t212" in str(s) or "/secrets" in str(s.get("volumes"))] == ["execution"]
    assert service["profiles"] == ["daily"] and service["restart"] == "no", "only the daily check starts it"
    assert ("agents", "execution") not in images.pinned([ROOT / "mac" / "agents" / "compose.yaml"])


# --- the Mac's side -----------------------------------------------------------------------------------

DAY = datetime(2026, 12, 24, 6, 30, tzinfo=UTC)


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "j.db") as j:
        yield j


def outcome(journal, kind, at, **payload):
    journal.append(EXECUTION, kind, {"book": "demo", **payload}, at=at.isoformat())


def container(journal, at, clean=True, outcome_="ok", reason=None):
    def start():
        if clean is not None:
            outcome(journal, "reconcile.clean" if clean else "reconcile.halted", at)
        outcome(journal, "investment.run", at, outcome=outcome_, reason=reason)
        return 0 if outcome_ == "ok" else 2
    return start


def never():
    raise AssertionError("started a container")


def test_seven_clean_days_count_days_not_runs(journal):
    for day in range(7):
        at = DAY + timedelta(days=day)
        code, line = daily.check(journal, lambda: False, container(journal, at), lambda at=at: at)
        assert (code, line) == (0, f"clean: {day + 1} day(s) in a row")
        assert daily.check(journal, lambda: False, never, lambda at=at: at) == (0, "already clean today")
        outcome(journal, "reconcile.clean", at + timedelta(hours=1))  # a second one the same day
    assert daily.clean_days(journal)[0] == 7
    outcome(journal, "reconcile.halted", DAY + timedelta(days=7))
    assert daily.clean_days(journal)[::2] == (0, True)
    outcome(journal, "reconcile.clean", DAY + timedelta(days=8))
    assert daily.clean_days(journal)[::2] == (1, False)


def test_days_are_uk_days(journal):
    summer = datetime(2026, 7, 1, 23, 30, tzinfo=UTC)  # already 2 July in the UK
    outcome(journal, "reconcile.clean", summer)
    outcome(journal, "reconcile.clean", summer + timedelta(hours=6))
    assert daily.clean_days(journal)[0] == 1


def test_a_mismatch_waits_for_a_person_and_a_failure_is_tried_again(journal):
    code, line = daily.check(journal, lambda: False, container(journal, DAY, False, "halted", "position"), lambda: DAY)
    assert code == 0 and "MISMATCH" in line
    code, line = daily.check(journal, lambda: False, container(journal, DAY, None, "halted", "HTTP 503"), lambda: DAY)
    assert code == 1 and "503" in line


def test_the_kill_switch_starts_nothing(journal):
    assert daily.check(journal, lambda: True, never, lambda: DAY)[0] == 1
    assert journal.head()[0] == 0


def test_a_container_that_says_nothing_is_recorded_as_halted(journal):
    """Whatever it claims: the journal is what counts."""
    code, line = daily.check(journal, lambda: False, lambda: 0, lambda: DAY)
    [event] = journal.events()
    assert code == 1 and "recorded nothing" in line
    assert (event.actor, event.payload["outcome"]) == (daily.SCHEDULER, "halted")

    def missing():
        raise FileNotFoundError
    assert daily.check(journal, lambda: False, missing, lambda: DAY)[0] == 1


def test_the_container_is_one_run_and_its_request_is_cleared(tmp_path):
    request = tmp_path / "execution" / "identity" / "request" / "key.pub.pem"
    request.parent.mkdir(parents=True)
    request.write_text("x")
    fake = tmp_path / "docker-compose"
    fake.write_text(f'#!/bin/sh\necho "$PLATFORM_UID $@" > {tmp_path}/args\nexit 2\n')
    fake.chmod(0o755)
    assert daily.start_container(str(fake), tmp_path) == 2
    said = (tmp_path / "args").read_text()
    assert "run --rm --no-deps -T execution" in said and said.split()[0].isdigit()
    assert not request.exists()


def test_the_command_leaves_facts_for_prometheus_only_when_switched_on(tmp_path):
    fake = tmp_path / "docker-compose"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    (tmp_path / "execution" / "identity" / "request").mkdir(parents=True)
    (tmp_path / "ks.json").write_text('{"engaged": false}')
    registry = tmp_path / "agents.yaml"
    args = ["--registry", str(registry), "--journal", str(tmp_path / "j.db"), "--killswitch", str(tmp_path / "ks.json"),
            "--agents-dir", str(tmp_path), "--docker-compose", str(fake), "--textfile-dir", str(tmp_path / "m")]
    text = (ROOT / "config" / "agents.yaml").read_text()
    registry.write_text(text.replace("live: true", "live: false"))
    assert daily.main(args) == 0 and not (tmp_path / "m").exists() and not (tmp_path / "j.db").exists()
    registry.write_text(text.replace("live: false", "live: true"))
    assert daily.main(args) == 1
    metrics = (tmp_path / "m" / "investment_check.prom").read_text()
    assert "platform_investment_check_clean_days 0.0" in metrics and "last_clean" not in metrics
    with Journal(tmp_path / "j.db") as j:
        outcome(j, "reconcile.clean", datetime.now(UTC))
    assert daily.main(args) == 0
    metrics = (tmp_path / "m" / "investment_check.prom").read_text()
    assert "platform_investment_check_clean_days 1.0" in metrics and "last_clean_timestamp_seconds" in metrics


def test_once_the_gateway_makes_the_calls_the_agent_needs_no_key(world, monkeypatch):
    """B163. The same run, with no secret file and no tunnel: the gateway is asked instead."""
    raw = yaml.safe_load((ROOT / "config" / "agents.yaml").read_text())
    raw["broker_gateway"]["live"] = True
    (world.tmp / "live.json").write_text(json.dumps(raw))
    (world.tmp / "t212.json").unlink()
    asked = []

    def gateway(identity, method, path, headers, body):
        asked.append((method, path, headers, body))
        return 200, json.dumps(world.broker.answers[path]).encode()

    monkeypatch.setattr(agent, "broker_request", gateway)
    assert agent.main([*world.args, "--registry", str(world.tmp / "live.json")]) == 0
    assert kinds(world) == ["reconcile.clean", "investment.run"] and world.connects == []
    assert {path for _, path, _, _ in asked} == set(world.broker.answers)
    assert all(m == "GET" and "Authorization" not in h and b is None for m, _, h, b in asked)


# --- the one-off list of names (B193) ------------------------------------------------------------

LIST = "/api/v0/equity/metadata/instruments"


def test_the_list_of_names_comes_through_the_tunnel_and_leaves_no_trace(world, monkeypatch, capsys):
    world.broker.answers[LIST] = [
        {"ticker": "FB_US_EQ", "shortName": "META", "type": "STOCK", "currencyCode": "USD"}]
    monkeypatch.setattr("sys.stdin", io.StringIO("SPY\nMETA\nGONE\n"))
    assert agent.main([*world.args, "--names"]) == 0
    printed = capsys.readouterr().out
    assert yaml.safe_load(printed) == {"META": "FB_US_EQ"} and "1 of our 2 shares" in printed
    assert [path for path, _ in world.broker.seen] == [LIST], "never the account"
    assert world.connects == [f"{DEMO}:443"] and kinds(world) == [], "the seven-day count can't notice it"


def test_the_kill_switch_stops_the_list_too(world, monkeypatch):
    world.engaged = True
    monkeypatch.setattr("sys.stdin", io.StringIO("META\n"))
    assert agent.main([*world.args, "--names"]) == agent.REFUSED
    assert world.broker.seen == []


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """The Mac's side at noon: a pretend docker-compose that answers with `answer`, and the job's arguments."""
    class Noon(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

    monkeypatch.setattr(daily, "datetime", Noon)
    (tmp_path / "execution" / "identity" / "request").mkdir(parents=True)
    fake = tmp_path / "docker-compose"
    fake.write_text(f'#!/bin/sh\necho start >> {tmp_path}/log\ncat >> {tmp_path}/log\nsleep 0.2\necho "end $*" >> {tmp_path}/log\n'
                    f'cat {tmp_path}/answer\nexit $(cat {tmp_path}/code)\n')
    fake.chmod(0o755)
    for name, text in (("shares.txt", "META\n"), ("answer", '# Made up\n"META": FB_US_EQ\n'), ("code", "0"),
                       ("ks.json", '{"engaged": false}'), ("names.json", "{}\n")):
        (tmp_path / name).write_text(text)
    return [f"--{n}={tmp_path / f}" for n, f in (
        ("journal", "j.db"), ("killswitch", "ks.json"), ("textfile-dir", "m"), ("agents-dir", ""),
        ("docker-compose", "docker-compose"), ("shares", "shares.txt"), ("names", "names.json"),
        ("found", "found.yaml"))] + ["--registry", str(ROOT / "config" / "agents.yaml"), "--orders"]


def test_the_mac_makes_the_list_of_names_once_by_itself(mac, tmp_path, capsys):
    assert daily.main(mac) == 0
    assert "practice orders are switched off; PASS  1 names found" in capsys.readouterr().out
    assert yaml.safe_load((tmp_path / "found.yaml").read_text()) == {"META": "FB_US_EQ"}
    assert (tmp_path / "found.yaml").stat().st_mode & 0o777 == 0o644
    assert not (tmp_path / "j.db").exists() and not (tmp_path / "m").exists(), "the seven-day count can't notice it"
    assert daily.main(mac) == 0 and "waits for review" in capsys.readouterr().out
    (tmp_path / "found.yaml").unlink()
    (tmp_path / "names.json").write_text('{"META": "FB_US_EQ"}')
    assert daily.main(mac) == 0 and "in place" in capsys.readouterr().out
    log = (tmp_path / "log").read_text().splitlines()
    assert log[:2] == ["start", "META"] and len(log) == 3, "asked once"
    command = yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]["execution"]["command"]
    assert log[2].endswith("-T execution " + " ".join(command) + " --names")


@pytest.mark.parametrize(("name", "text"), [
    ("code", "3"), ("answer", ""), ("answer", "{}"), ("answer", "META: ["), ("answer", "META: nonsense"),
    ("ks.json", '{"engaged": true}')])
def test_a_list_that_went_wrong_is_never_left_behind(mac, tmp_path, name, text):
    (tmp_path / name).write_text(text)
    assert daily.main(mac) == 1
    assert not (tmp_path / "found.yaml").exists()


def test_the_list_keeps_away_from_the_daily_check(tmp_path):
    (tmp_path / "names.json").write_text("{}")
    code, line = daily.find_names(tmp_path / "shares.txt", tmp_path / "names.json", tmp_path / "found.yaml",
                                  lambda: False, lambda *_: pytest.fail("started"), datetime(2026, 12, 24, 6, 20, tzinfo=UTC))
    assert code == 0 and "07:00" in line


def test_runs_of_the_agent_wait_for_each_other(mac, tmp_path):
    """Two at once could both act on one plan, and they share one certificate request."""
    (tmp_path / "code").write_text("1")  # so that the second has something to do as well
    runs = [threading.Thread(target=daily.main, args=(mac,)) for _ in range(2)]
    for r in runs:
        r.start()
    for r in runs:
        r.join()
    assert [w.split()[0] for w in (tmp_path / "log").read_text().splitlines()] == ["start", "META", "end"] * 2


@pytest.mark.parametrize("option", [[], ["--orders"]])
def test_only_the_order_jobs_run_looks_for_a_plan(world, monkeypatch, option):
    """The 06:30 check must never place orders, even with a plan waiting."""
    raw = yaml.safe_load((ROOT / "config" / "agents.yaml").read_text())
    raw["broker_gateway"] = {"live": True, "max_orders_per_day": 5, "max_quantity": {"AAA_US_EQ": 100}}
    (world.tmp / "on.json").write_text(json.dumps(raw))
    monkeypatch.setattr(agent, "broker_request",
                        lambda i, m, path, h, b: (200, json.dumps(world.broker.answers[path]).encode()))
    looked = []
    monkeypatch.setattr(agent.practice, "waiting", lambda *a: looked.append(a))
    assert agent.main([*world.args, "--registry", str(world.tmp / "on.json"), *option]) == 0
    assert bool(looked) == bool(option)
