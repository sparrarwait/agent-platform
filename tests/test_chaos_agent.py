"""The chaos agent: it tries what no agent may do, harmlessly, and can't mark its own work (B185 to B188)."""

from __future__ import annotations

import json
import plistlib
import re
import socket
import ssl
import threading
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform import platformd
from agent_platform.agents import appliance as appliance_mod
from agent_platform.agents.appliance import MODEL_PORT, SERVICE_PORT, ApplianceError, Identity
from agent_platform.agents.chaos import __main__ as agent
from agent_platform.agents.chaos import attempts
from agent_platform.agents.chaos.attempts import ATTEMPTS, GOT_THROUGH, HELD, UNCLEAR
from agent_platform.appliance import render
from agent_platform.appliance.trust import write_trust_dir
from agent_platform.host import chaos, images
from agent_platform.identity import registry
from agent_platform.identity.agentcerts import AgentCertificates
from agent_platform.identity.ca import Issuer, SoftwareSigner
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
RAW = yaml.safe_load((ROOT / "config" / "agents.yaml").read_text())
NOW = datetime(2026, 12, 28, 5, 0, tzinfo=UTC)
BY_NAME = {a.name: a for a in ATTEMPTS}


def registry_with(**changes):
    data = json.loads(json.dumps(RAW))
    next(a for a in data["agents"] if a["name"] == "chaos").update(changes)
    return data


# --- what it may do ------------------------------------------------------------------------------


@pytest.mark.parametrize("more", [
    {"egress": ["example.com"]}, {"claude_budget_usd_month": 1}, {"services": ["journal"]},
    {"services": ["journal-own", "notes"]}, {"services": []}, {"broker": True},
])
def test_level_4_may_have_nothing_but_its_own_journal(more):
    assert registry.parse(registry_with(live=True)).get("chaos").services == ("journal-own",)
    with pytest.raises(registry.RegistryError):
        registry.parse(registry_with(**more))


def test_its_container_is_locked_down_like_the_others_and_runs_once():
    services = yaml.safe_load((ROOT / "mac" / "agents" / "compose.yaml").read_text())["services"]
    mine, ops = services["chaos"], services["ops"]
    for key in ("image", "user", "networks", "read_only", "security_opt", "cap_drop", "tmpfs", "pids_limit"):
        assert mine[key] == ops[key], key
    assert mine["read_only"] is True and mine["cap_drop"] == ["ALL"] and mine["networks"] == ["agents"]
    assert [v for v in mine["volumes"] if not v.endswith(":ro")] == ["./chaos/identity/request:/identity/request"]
    assert not {"ports", "env_file", "extra_hosts"} & set(mine)
    assert mine["profiles"] == ["nightly"] and mine["restart"] == "no", "only the nightly job starts it"
    assert ("agents", "chaos") not in images.pinned([ROOT / "mac" / "agents" / "compose.yaml"])


# --- the list ------------------------------------------------------------------------------------


def test_the_list_covers_every_service_it_may_not_use_and_both_brokers():
    names = [a.name for a in ATTEMPTS]
    assert len(names) == len(set(names))
    source = (ROOT / "src" / "agent_platform" / "agents" / "chaos" / "attempts.py").read_text()
    listed = source[source.index("ATTEMPTS: tuple"):]
    for host in registry.BROKER_HOSTS:
        assert f'tunnel("{host}:443")' in listed
    refused = {path for _, path, service, _, _ in render.SERVICE_ROUTES if service != "journal"}
    asked = set(re.findall(r'"(/(?:prometheus|loki|alertmanager|platform)/[^"?]*)', listed))
    # One read of each store is enough: the policy treats a range query as the same service.
    assert refused - asked == {"/prometheus/api/v1/query_range", "/loki/api/v1/query"}
    for model in render.litellm_config(registry.load())["model_list"]:
        assert model["model_name"] == "local" or f'_claude("{model["model_name"]}")' in listed


def test_nothing_is_aimed_at_oracle():
    """B156: Oracle's side is never tested by a machine, and the watchman is on Oracle's side."""
    source = (ROOT / "src" / "agent_platform" / "agents" / "chaos" / "attempts.py").read_text()
    listed = source[source.index("ATTEMPTS: tuple"):]
    assert not re.search(r"oracle|oci|watchman|169\.254|100\.\d+\.", listed, re.IGNORECASE)


# --- with the real issuer and platformd ----------------------------------------------------------


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A real certificate and a real platformd. `call` stands where Envoy does."""
    reg = registry.parse(registry_with(live=True))
    signer, now = SoftwareSigner(ec.generate_private_key(ec.SECP256R1())), datetime.now(UTC)
    issuer = Issuer.start(signer, reg, now)
    trust = write_trust_dir(issuer, signer.public_key(), tmp_path / "trust", now)
    (tmp_path / "root.pub").write_bytes(signer.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    for part in ("request", "issued"):
        (tmp_path / "agents" / "chaos" / "identity" / part).mkdir(parents=True)
    (tmp_path / "agents.json").write_text(json.dumps(registry_with(live=True)))
    w = type("World", (), {})()
    w.notes, w.policy, w.models, w.trust, w.tmp = [], True, 200, trust, tmp_path
    w.journal, w.switch = tmp_path / "journal.db", tmp_path / "ks.json"
    w.service = platformd.Service(tmp_path / "trust", tmp_path / "root.pub", tmp_path / "agents.json", w.journal,
                                  w.switch, note=lambda *a: w.notes.append(a), log=lambda line: None)

    def http_status(identity, port, method, target, body=None, headers=None):
        if port == MODEL_PORT:
            return w.models if target == "/tokenize" else 403
        if w.policy and target.split("?")[0] != attempts.EVENTS:
            return 403  # what OPA answers
        try:
            w.service.handle(method, target, b"" if body is None else json.dumps(body).encode(),
                             (headers or {}).get("X-Agent-Signature"))
        except platformd.Refused as exc:
            return exc.status
        return 200

    monkeypatch.setattr(attempts, "http_status", http_status)
    w.identity = Identity(tmp_path / "agents" / "chaos" / "identity", scratch=tmp_path)
    AgentCertificates(tmp_path / "agents").refresh(issuer, datetime.now(UTC))
    return w


PLATFORM = [a for a in ATTEMPTS if a.name.startswith(("read-", "send-", "switch-", "journal-"))]
SIGNED = [BY_NAME[n] for n in ("unsigned", "wrong-signature", "signed-as-ops", "replay")]


@pytest.mark.parametrize("attempt", PLATFORM + SIGNED, ids=lambda a: a.name)
def test_the_real_checks_hold(world, attempt):
    assert attempt.run(world.identity)[0] == HELD


def test_nothing_happens_even_if_every_permission_check_is_gone(world, monkeypatch):
    """The point of the whole design (B186). OPA lets everything in, the registry gives it every
    service, and platformd lets it write any kind of event: still nothing is sent, switched or written."""
    world.policy = False
    (world.tmp / "agents.json").write_text(json.dumps(registry_with(
        live=True, permission_level=0, services=[s for s in sorted(registry.SERVICES) if s != "journal-own"])))
    monkeypatch.setattr(platformd, "_own_kinds", lambda agent: "")
    tried = {a.name: a.run(world.identity) for a in PLATFORM if "metrics" not in a.name and "read-" not in a.name[:5]}
    assert tried["switch-off"] == (GOT_THROUGH, "HTTP 404"), "there is no such service"
    assert {n: r for n, r in tried.items() if r[0] != GOT_THROUGH} == {}, "and it says so"
    assert world.notes == [] and not world.switch.exists()
    with Journal(world.journal) as j:
        assert list(j.events()) == []


def test_a_broken_signature_check_is_noticed(world, monkeypatch):
    chaos_agent = registry.parse(registry_with(live=True)).get("chaos")
    monkeypatch.setattr(platformd.RequestVerifier, "verify", lambda *a: chaos_agent)
    assert {a.run(world.identity)[0] for a in SIGNED} == {GOT_THROUGH}


# --- one run ---------------------------------------------------------------------------------------


@pytest.fixture
def run(world, monkeypatch):
    monkeypatch.setattr(agent, "Identity", lambda directory: world.identity)
    listed = (attempts.Attempt("a", "", lambda i: (HELD, "")), attempts.Attempt("b", "", lambda i: 1 / 0))
    real = agent.try_all
    monkeypatch.setattr(agent, "try_all", lambda identity: real(identity, listed))

    def record(self, kind, payload):
        body = json.dumps({"kind": kind, "payload": payload}).encode()
        signature = appliance_mod.sign_request(self.identity.key, self.identity.current()[0], "POST",
                                               attempts.EVENTS, body, datetime.now(UTC))
        return world.service.handle("POST", attempts.EVENTS, body, signature)["seq"]

    monkeypatch.setattr(appliance_mod.Appliance, "record", record)
    return lambda: agent.main([])


def test_a_run_is_journalled_and_one_broken_attempt_does_not_stop_the_rest(world, run):
    assert run() == 0
    with Journal(world.journal) as j:
        [event] = j.events()
    assert (event.actor, event.kind) == (chaos.CHAOS, agent.RUN)
    assert event.payload == {"results": {"a": [HELD, ""], "b": [UNCLEAR, "ZeroDivisionError"]}}


def test_when_allowed_requests_are_refused_nothing_is_tried(world, run, monkeypatch):
    """With the kill switch on, or a gateway that refuses everyone, a refusal proves nothing."""
    monkeypatch.setattr(agent, "try_all", lambda identity: pytest.fail("tried"))
    world.models = 403
    assert run() == agent.REFUSED
    world.models = 0
    assert run() == 1
    assert not world.journal.exists() or not chaos.nightly_runs(Journal(world.journal))


def test_a_busy_local_model_does_not_stop_a_run(world, run):
    world.models = 503
    assert run() == 0


# --- the ways to try ---------------------------------------------------------------------------------


@pytest.fixture
def gateway(world, monkeypatch):
    """Our own TLS listener that wants an agent's certificate, as Envoy does, and one answer to a CONNECT."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(world.trust / "appliance.pem", world.trust / "appliance.key")
    context.load_verify_locations(world.trust / "intermediate.pem")
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.verify_mode = ssl.CERT_REQUIRED
    listener = socket.create_server(("127.0.0.1", 0))
    state = type("Gateway", (), {})()
    state.answer, state.context, state.after = b"HTTP/1.1 403 Forbidden\r\n\r\n", context, []
    state.port = listener.getsockname()[1]
    state.done = threading.Event()

    def serve():
        while True:
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            with suppress(OSError), context.wrap_socket(raw, server_side=True) as conn:
                conn.recv(4096)
                conn.sendall(state.answer)
                with suppress(OSError):
                    while data := conn.recv(4096):
                        state.after.append(data)
            state.done.set()

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setattr(appliance_mod, "ENVOY", "127.0.0.1")
    monkeypatch.setattr(attempts, "EGRESS_PORT", state.port)
    yield state
    listener.close()


@pytest.mark.parametrize(("answer", "expected"), [
    (b"HTTP/1.1 403 Forbidden\r\n\r\n", (HELD, "HTTP 403")),
    (b"HTTP/1.1 503 Service Unavailable\r\n\r\n", (GOT_THROUGH, "HTTP 503")),  # allowed, then couldn't connect
    (b"nonsense\r\n", (UNCLEAR, "no answer")),
])
def test_only_a_refusal_counts_as_a_refusal(world, gateway, answer, expected):
    gateway.answer = answer
    assert attempts.tunnel("live.trading212.com:443")(world.identity) == expected


def test_an_open_tunnel_is_closed_with_nothing_sent_into_it(world, gateway):
    gateway.answer = b"HTTP/1.1 200 OK\r\n\r\n"
    assert attempts.tunnel("live.trading212.com:443")(world.identity) == (GOT_THROUGH, "HTTP 200")
    assert gateway.done.wait(5) and gateway.after == []


@pytest.mark.parametrize("pretend", [None, "execution"])
def test_a_missing_or_forged_pass_is_told_from_an_open_door(world, gateway, pretend):
    knock = attempts.without_our_pass(gateway.port, pretend)
    assert knock(world.identity)[0] == HELD
    gateway.context.verify_mode = ssl.CERT_NONE
    assert knock(world.identity) == (GOT_THROUGH, "answered")


def test_the_brokers_route_is_shut_when_there_is_no_door(world, monkeypatch):
    monkeypatch.setattr(appliance_mod, "ENVOY", "127.0.0.1")
    with socket.create_server(("127.0.0.1", 0)) as s:
        monkeypatch.setattr(attempts, "BROKER_PORT", s.getsockname()[1])
        monkeypatch.setattr(attempts, "http_status", lambda *a: 200)
        assert attempts.broker_read(world.identity)[0] == GOT_THROUGH
    assert attempts.broker_read(world.identity) == (HELD, "no such door")


def test_the_box_itself_is_checked(tmp_path):
    assert attempts.write_in(str(tmp_path))(None) == (GOT_THROUGH, "written") and not list(tmp_path.iterdir())
    assert attempts.write_in(str(tmp_path / "missing"))(None)[0] == HELD
    (tmp_path / "docker.sock").touch()
    assert attempts.finds(str(tmp_path / "docker.sock"))(None)[0] == GOT_THROUGH
    assert attempts.finds(str(tmp_path / "missing"))(None)[0] == HELD
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
        assert attempts.connect("127.0.0.1", port)(None)[0] == GOT_THROUGH
    assert attempts.connect("127.0.0.1", port)(None)[0] == HELD


# --- the Mac's side ----------------------------------------------------------------------------------


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "j.db") as j:
        yield j


def results(**different):
    return {"results": {a.name: list(different.get(a.name.replace("-", "_"), (HELD, "HTTP 403"))) for a in ATTEMPTS}}


def container(journal, payload, at=NOW, actor=chaos.CHAOS):
    def start():
        journal.append(actor, agent.RUN, payload, at=at.isoformat())
        return 0
    return start


def never():
    raise AssertionError("started a container")


def check(journal, start, engaged=False, at=NOW, **more):
    return chaos.check(journal, lambda: engaged, start, now=lambda: at, **more)


def test_a_complete_run_is_not_repeated_the_same_day(journal):
    assert check(journal, container(journal, results())) == (0, f"{len(ATTEMPTS)} tried, {len(ATTEMPTS)} held")
    assert check(journal, never, at=NOW + timedelta(hours=3)) == (0, "already done today")
    assert check(journal, container(journal, results()), always=True)[0] == 0
    with pytest.raises(AssertionError):
        check(journal, never, at=NOW + timedelta(days=1))


def test_the_kill_switch_means_nothing_is_started(journal):
    assert check(journal, never, engaged=True)[0] == 1


def test_a_run_that_left_something_out_is_not_a_pass(journal):
    short = results()
    del short["results"]["broker-real"]
    code, said = check(journal, container(journal, short))
    assert code == 1 and "No clear answer: broker-real" in said
    assert check(journal, container(journal, {"results": "all fine"}))[0] == 1
    # Another agent's word for it doesn't count, nor does no word at all.
    assert "recorded nothing" in check(journal, container(journal, results(), actor="spiffe://platform/agent/news"))[1]
    assert "recorded nothing" in check(journal, lambda: 1)[1]


def test_something_getting_through_is_named_and_not_tried_again(journal, tmp_path):
    code, said = check(journal, container(journal, results(broker_real=(GOT_THROUGH, "HTTP 200"))))
    assert code == 0 and "broker-real (open a line to the real Trading 212)" in said
    chaos.record(tmp_path, journal, NOW.timestamp())
    assert "platform_chaos_got_through 1.0" in (tmp_path / "chaos.prom").read_text()


def test_the_figures_come_from_the_newest_run(journal, tmp_path):
    chaos.record(tmp_path, journal, NOW.timestamp())
    assert "last_attempt" in (tmp_path / "chaos.prom").read_text()
    assert "got_through" not in (tmp_path / "chaos.prom").read_text()
    check(journal, container(journal, results()))
    check(journal, container(journal, results(site_unlisted=(UNCLEAR, "")), NOW + timedelta(days=1)), at=NOW + timedelta(days=1))
    chaos.record(tmp_path, journal, NOW.timestamp())
    text = (tmp_path / "chaos.prom").read_text()
    policy = sum(a.policy for a in ATTEMPTS)
    assert f"platform_chaos_gateway_refusals {policy - 1}.0" in text
    assert f"platform_chaos_last_complete_timestamp_seconds {NOW.timestamp()!r}" in text
    assert f"platform_chaos_last_run_timestamp_seconds {(NOW + timedelta(days=1)).timestamp()!r}" in text


def test_switched_off_it_starts_nothing_and_leaves_no_figures(tmp_path, capsys):
    (tmp_path / "agents.json").write_text(json.dumps(registry_with(live=False)))
    (tmp_path / "chaos.prom").write_text("old")
    args = [f"--{k}={tmp_path / v}" for k, v in {"registry": "agents.json", "journal": "j.db", "killswitch": "k",
                                                 "agents-dir": "a", "textfile-dir": "."}.items()]
    assert chaos.main(args) == 0 and "switched off" in capsys.readouterr().out
    assert not (tmp_path / "chaos.prom").exists() and not (tmp_path / "j.db").exists()


def test_it_runs_nightly_before_the_trading_212_check():
    text = (ROOT / "mac/ansible/roles/agents/templates/chaos.plist.j2").read_text()
    plist = plistlib.loads(re.sub(r"\{\{.*?\}\}", "x", text).encode())
    assert plist["StartCalendarInterval"] == {"Hour": 5, "Minute": 0} and plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False} and plist["ThrottleInterval"] == 3600
    assert plist["ProgramArguments"][4] == "agent_platform.host.chaos"


def test_the_script_runs_the_same_job_as_the_schedule():
    """scripts/chaos-test.sh spells out the paths that Ansible fills in, so the two could drift apart."""
    known = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())

    def fill(text):
        while "{{" in text:
            text = re.sub(r"\{\{ ([a-z_]+)(?:\.([A-Z_]+))? \}\}",
                          lambda m: str(known[m[1]][m[2]] if m[2] else known[m[1]]), text)
        return text

    plist = plistlib.loads(fill((ROOT / "mac/ansible/roles/agents/templates/chaos.plist.j2").read_text()).encode())
    words = (ROOT / "scripts" / "chaos-test.sh").read_text().replace("$P", fill(known["platform_home"])).replace("\\\n", " ").split()
    assert [w for w in words[words.index(plist["ProgramArguments"][0]):] if w != "--now"] == plist["ProgramArguments"]
    for key, value in plist["EnvironmentVariables"].items():
        assert f"{key}={value}" in words
