"""The inline appliance (B7, B49): increment 7's "done when".

Off-list hosts are blocked, Claude needs a budget, broker access is the execution agent's
alone, and the kill switch stops everything. The Rego policy itself is tested with
`opa test`; Envoy's generated config is validated by Envoy itself in CI.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from agent_platform import platformd
from agent_platform.appliance import killswitch, render
from agent_platform.appliance.trust import FILES, write_trust_dir
from agent_platform.identity.ca import IdentityError, Issuer, SoftwareSigner, issue_system
from agent_platform.identity.registry import BrokerGateway, load
from agent_platform.secrets import fetch

ROOT = Path(__file__).resolve().parent.parent
APPLIANCE = ROOT / "mac" / "appliance"
COMPOSE = yaml.safe_load((APPLIANCE / "compose.yaml").read_text())
SERVICES = COMPOSE["services"]
_loaded = load()
REGISTRY = replace(_loaded, agents={n: replace(a, live=True) for n, a in _loaded.agents.items()})  # all switched on
BROKERED = replace(REGISTRY, broker_gateway=BrokerGateway(True, 3, {"VUSAl_EQ": Decimal("2.5")}))
WATCHMAN = "10.20.1.10"  # a private test address; the real one is passed in at deploy time
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
IN_CI = os.environ.get("CI") == "true"


@pytest.fixture(scope="module")
def envoy():
    return render.envoy_config(REGISTRY, WATCHMAN)


def listeners(cfg):
    return {lst["name"]: lst for lst in cfg["static_resources"]["listeners"]}


def clusters(cfg):
    return {c["name"]: c for c in cfg["static_resources"]["clusters"]}


def hcm(listener):
    return listener["filter_chains"][0]["filters"][0]["typed_config"]


# --- OPA data ------------------------------------------------------------------------------


def test_an_agent_that_is_switched_off_is_unknown_to_opa():
    """B165. The rules refuse any agent that isn't in this data."""
    assert set(render.opa_data(_loaded)["agents"]) == {n for n, a in _loaded.agents.items() if a.live}


def test_opa_data_mirrors_the_registry():
    data = render.opa_data(REGISTRY)
    assert set(data["agents"]) == set(REGISTRY.agents)
    assert data["agents"]["research"] == {"egress": [], "claude_budget_usd_month": 0.0, "broker": False,
                                          "services": [], "gateway_fetch": False}
    assert data["agents"]["execution"]["broker"] is True
    assert set(data["broker_hosts"]) == {"demo.trading212.com", "live.trading212.com"}
    routes = {m["model_name"] for m in render.litellm_config(REGISTRY)["model_list"]}
    assert set(data["models"]) == routes
    assert data["models"]["local"] == {"claude": False}
    assert all(v["claude"] for k, v in data["models"].items() if k != "local")


# --- Envoy ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["models", "egress", "services", "web"])
def test_listeners_require_agent_certificates(envoy, name):
    tls = listeners(envoy)[name]["filter_chains"][0]["transport_socket"]["typed_config"]
    assert tls["require_client_certificate"] is True
    ctx = tls["common_tls_context"]
    assert ctx["tls_params"]["tls_minimum_protocol_version"] == "TLSv1_3"
    combined = ctx["combined_validation_context"]
    assert combined["validation_context_sds_secret_config"]["name"] == "agent_ca"
    assert ctx["tls_certificate_sds_secret_configs"][0]["name"] == "appliance_server"
    [san] = combined["default_validation_context"]["match_typed_subject_alt_names"]
    assert san == {"san_type": "URI", "matcher": {"prefix": "spiffe://platform/agent/"}}


@pytest.mark.parametrize("name", ["models", "egress", "services", "web"])
def test_every_request_is_checked_by_opa_and_fails_closed(envoy, name):
    filters = hcm(listeners(envoy)[name])["http_filters"]
    assert filters[0]["name"] == "envoy.filters.http.ext_authz", "OPA must be the first filter"
    cfg = filters[0]["typed_config"]
    assert cfg["failure_mode_allow"] is False
    assert cfg["grpc_service"]["envoy_grpc"]["cluster_name"] == "opa"
    assert filters[-1]["name"] == "envoy.filters.http.router"


def test_model_calls_carry_the_verified_agent_id(envoy):
    tokenizer, route = hcm(listeners(envoy)["models"])["route_config"]["virtual_hosts"][0]["routes"]
    assert (tokenizer["match"], tokenizer["route"]["cluster"]) == ({"path": "/tokenize"}, "local_model")
    assert route["route"]["cluster"] == "litellm"
    [header] = route["request_headers_to_add"]
    assert header["header"] == {"key": "x-agent-id", "value": "%DOWNSTREAM_PEER_URI_SAN%"}
    assert header["append_action"] == "OVERWRITE_IF_EXISTS_OR_ADD", "agents must not be able to set it"


def test_broker_host_goes_through_the_watchman_tunnel_only(envoy):
    routes = hcm(listeners(envoy)["egress"])["route_config"]["virtual_hosts"][0]["routes"]
    broker = [r for r in routes if "trading212" in json.dumps(r)]
    assert [r["match"]["headers"][0]["string_match"]["exact"] for r in broker] == ["demo.trading212.com:443"]
    assert broker[0]["route"]["cluster"] == "broker_demo_trading212_com"
    internal = listeners(envoy)["broker_demo_trading212_com"]
    tcp = internal["filter_chains"][0]["filters"][0]["typed_config"]
    assert tcp["cluster"] == "watchman_broker_proxy"
    assert tcp["tunneling_config"]["hostname"] == "demo.trading212.com:443"
    addr = clusters(envoy)["watchman_broker_proxy"]["load_assignment"]["endpoints"][0]["lb_endpoints"][0]
    assert addr["endpoint"]["address"]["socket_address"] == {"address": WATCHMAN, "port_value": 3128}


def test_live_broker_has_no_route_until_the_registry_grants_it(envoy):
    assert "broker_live_trading212_com" not in listeners(envoy)


# --- Trading 212 through the gateway (B163) ----------------------------------------------------


def test_the_gateways_broker_route_does_not_exist_until_it_is_switched_on(envoy):
    assert load().broker_gateway == BrokerGateway(), "off, and no order listed, until M2"
    assert "broker" not in listeners(envoy) and "broker_api" not in clusters(envoy)
    assert "credential_injector" not in json.dumps(envoy)


def test_the_gateway_checks_then_counts_then_adds_the_key():
    listener = listeners(render.envoy_config(BROKERED, WATCHMAN))["broker"]
    assert listener["address"]["socket_address"]["port_value"] == 10003
    assert listener["filter_chains"][0]["transport_socket"]["typed_config"]["require_client_certificate"] is True
    authz, limit, key, router = hcm(listener)["http_filters"]
    assert authz["name"].endswith("ext_authz") and authz["typed_config"]["failure_mode_allow"] is False
    assert authz["typed_config"]["with_request_body"]["allow_partial_message"] is False
    assert limit["name"].endswith("local_ratelimit") and router["name"].endswith("router")
    assert key["typed_config"]["overwrite"] is True, "whatever the agent sent is replaced"
    assert key["typed_config"]["allow_request_without_credential"] is False


def test_the_gateway_routes_only_trading212s_reads_and_market_orders_and_never_retries():
    routes = hcm(listeners(render.envoy_config(BROKERED, WATCHMAN))["broker"])["route_config"]["virtual_hosts"][0]["routes"]
    *real, last = routes
    asked = {(r["match"]["headers"][0]["string_match"]["exact"], r["match"]["path"]) for r in real}
    assert asked == {("GET", p) for p in render.BROKER_READS} | {("POST", render.BROKER_ORDER_PATH)}
    assert last == {"match": {"prefix": "/"}, "direct_response": {"status": 404}}
    assert "retry" not in json.dumps(routes) and "hedge" not in json.dumps(routes)
    bucket = real[-1]["typed_per_filter_config"]["envoy.filters.http.local_ratelimit"]["token_bucket"]
    assert bucket == {"max_tokens": 3, "tokens_per_fill": 3, "fill_interval": "86400s"}
    without = render.broker_routes(0)
    assert not any("POST" in json.dumps(r) for r in without)


def test_the_gateways_call_is_checked_tls_through_the_watchman():
    cfg = render.envoy_config(BROKERED, WATCHMAN)
    api = clusters(cfg)["broker_api"]
    endpoint = api["load_assignment"]["endpoints"][0]["lb_endpoints"][0]["endpoint"]["address"]
    assert endpoint == {"envoy_internal_address": {"server_listener_name": "broker_demo_trading212_com"}}
    tls = api["transport_socket"]["typed_config"]
    assert tls["sni"] == "demo.trading212.com"
    validation = tls["common_tls_context"]["validation_context"]
    assert validation["match_typed_subject_alt_names"] == [{"san_type": "DNS", "matcher": {"exact": "demo.trading212.com"}}]
    assert validation["trusted_ca"]["filename"]


def test_the_agents_own_tunnel_to_a_broker_closes_when_the_gateway_takes_over():
    routes = hcm(listeners(render.envoy_config(BROKERED, WATCHMAN))["egress"])["route_config"]["virtual_hosts"][0]["routes"]
    closed = {r["match"]["headers"][0]["string_match"]["prefix"]: r["direct_response"]["status"]
              for r in routes[:2]}
    assert closed == {"demo.trading212.com": 403, "live.trading212.com": 403}
    assert {r["route"]["cluster"] for r in routes[2:] if "route" in r} == {"outside", "mail_out"}, "and they come first"


def test_a_mail_server_is_reached_on_its_sending_port_only(envoy):
    by_name = listeners(envoy)
    routes = hcm(by_name["egress"])["route_config"]["virtual_hosts"][0]["routes"]
    asked = {r["match"]["headers"][0]["string_match"].get("exact"): r["route"]["cluster"] for r in routes if "route" in r}
    assert asked["smtp.gmail.com:465"] == "mail_out" and "smtp.gmail.com:443" not in asked
    out = by_name["mail_out"]["filter_chains"][0]["filters"][0]["typed_config"]
    assert out["port_value"] == 465


# --- pages the gateway fetches (B350) ----------------------------------------------------------


def test_a_fetched_page_can_only_go_to_the_site_it_names(envoy):
    """tests/test_web_gateway.py tries it for real. This one catches a site without its own checks."""
    *sites, rest = hcm(listeners(envoy)["web"])["route_config"]["virtual_hosts"]
    listed = {h for a in load().agents.values() if a.gateway_fetch for h in a.egress}
    assert {d for v in sites for d in v["domains"]} == listed
    for site in sites:
        fetch, otherwise = site["routes"]
        assert fetch["route"]["cluster"] == "web" and otherwise["direct_response"] == {"status": 403}
    upstream = clusters(envoy)["web"]["typed_extension_protocol_options"]
    [options] = upstream.values()  # the certificate has to be the one for the name that was asked for
    assert options["upstream_http_protocol_options"] == {"auto_sni": True, "auto_san_validation": True}
    names = [f["name"].rsplit(".", 1)[-1] for f in hcm(listeners(envoy)["web"])["http_filters"]]
    assert names == ["ext_authz", "lua", "local_ratelimit", "dynamic_forward_proxy", "rbac", "router"]
    assert rest["domains"] == ["*"] and [r["direct_response"] for r in rest["routes"]] == [{"status": 403}]


# --- tunnels that are already open (B242) ------------------------------------------------------


@pytest.mark.parametrize("registry", [REGISTRY, BROKERED], ids=["today", "broker_gateway"])
def test_every_tunnel_passes_a_gate_that_asks_the_kill_switch(registry):
    """tests/test_open_tunnels.py tries it for real. This one catches a new route that goes round it."""
    cfg = render.envoy_config(registry, WATCHMAN)
    connect = hcm(listeners(cfg)["egress"])
    assert connect["common_http_protocol_options"] == {"max_stream_duration": "120s"}
    routes = connect["route_config"]["virtual_hosts"][0]["routes"]
    assert routes[-1] == {"match": {"connect_matcher": {}}, "direct_response": {"status": 403}}
    gates = {r["route"]["cluster"] for r in routes if "route" in r}
    assert "outside" in gates
    for name in gates:
        gate = clusters(cfg)[name]
        assert gate["close_connections_on_host_health_failure"] is True
        assert gate["common_lb_config"]["healthy_panic_threshold"] == {"value": 0}, "never use a shut gate"
        [check] = gate["health_checks"]
        assert check["interval"] == check["no_traffic_interval"] == check["unhealthy_interval"] == "1s"
        assert bytes.fromhex(check["http_health_check"]["receive"][0]["text"]) == b'{"engaged": false}'
        [endpoint] = gate["load_assignment"]["endpoints"][0]["lb_endpoints"]
        asked = endpoint["endpoint"]["health_check_config"]["address"]["socket_address"]
        listener = listeners(cfg)["killswitch_check"]
        assert listener["address"]["socket_address"] == asked and asked["address"] == "127.0.0.1"
        assert listener["filter_chains"][0]["filters"][0]["typed_config"]["cluster"] == "killswitch"
    listed = {h for a in registry.agents.values() for h in a.egress} - render.BROKER_HOSTS
    for r in routes:
        if r.get("route", {}).get("cluster") in ("outside", "mail_out"):
            host, port = r["match"]["headers"][0]["string_match"]["exact"].split(":")
            assert port == ("465" if r["route"]["cluster"] == "mail_out" else "443")
            assert f'"inline_string": "{host}"' in json.dumps(r["typed_per_filter_config"])
            listed.remove(host)
    assert not listed, "every listed site has a route"


def test_a_gateway_route_nobody_may_use_is_a_mistake():
    nobody = replace(BROKERED, agents={n: replace(a, egress=()) for n, a in BROKERED.agents.items()})
    with pytest.raises(ValueError, match="no agent may reach"):
        render.envoy_config(nobody, WATCHMAN)


def test_watchman_address_must_be_an_ip():
    with pytest.raises(ValueError):
        render.envoy_config(REGISTRY, "watchman; rm -rf /")


def test_admin_interface_is_loopback_only(envoy):
    assert envoy["admin"]["address"]["socket_address"]["address"] == "127.0.0.1"


def test_service_routes_are_exact_and_the_only_ones(envoy):
    """B150: the platform's services are a fixed list, and none turns the kill switch off."""
    *routes, rest = hcm(listeners(envoy)["services"])["route_config"]["virtual_hosts"][0]["routes"]
    assert rest == {"match": {"prefix": "/"}, "direct_response": {"status": 404}}
    assert all(set(r["match"]) == {"path", "headers"} for r in routes)
    asked = {(r["match"]["headers"][0]["string_match"]["exact"], r["match"]["path"]) for r in routes}
    assert asked == {(r["method"], r["path"]) for r in render.opa_data(REGISTRY)["service_routes"]}
    assert [p for _, p in asked if "killswitch" in p] == ["/platform/killswitch/engage"]
    assert {m for m, p in asked if not p.startswith("/platform/")} == {"GET"}
    for name, port in render.SERVICE_CLUSTERS.items():
        address = clusters(envoy)[name]["load_assignment"]["endpoints"][0]["lb_endpoints"][0]["endpoint"]["address"]
        assert address["socket_address"] == {"address": "host.docker.internal", "port_value": port}


def test_platformd_is_told_who_is_calling_and_uses_it_only_for_its_log(envoy, tmp_path):
    """B188: the name comes from the certificate, over anything the agent sent, and decides nothing."""
    *routes, _ = hcm(listeners(envoy)["services"])["route_config"]["virtual_hosts"][0]["routes"]
    for route in routes:
        told = route["route"]["cluster"] == "platformd"
        assert route.get("request_headers_to_add", []) == ([render.CALLER_HEADER] if told else [])
    assert render.CALLER_HEADER["append_action"] == "OVERWRITE_IF_EXISTS_OR_ADD"

    lines = []
    service = platformd.Service(*[tmp_path / "x"] * 5, log=lambda line: lines.append(json.loads(line)))
    server = platformd.ThreadingHTTPServer(("127.0.0.1", 0), platformd.make_handler(service))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for name in ("spiffe://platform/agent/chaos", 'x", "agent": "', ""):
            conn = http.client.HTTPConnection(*server.server_address, timeout=5)
            conn.request("GET", "/platform/journal/events", headers={"X-Agent-Id": name})
            assert conn.getresponse().status == 401, "a name is not a signature"
            conn.close()
    finally:
        server.shutdown()
        server.server_close()
    assert [line["caller"] for line in lines] == ["chaos", "", ""]


# --- metrics (B101) ---------------------------------------------------------------------------


def test_metrics_listener_admits_only_the_metrics_subnet(envoy):
    import ipaddress

    lst = listeners(envoy)["metrics"]
    assert lst["address"]["socket_address"]["port_value"] == render.METRICS_PORT
    rbac, http = lst["filter_chains"][0]["filters"]
    assert rbac["name"] == "envoy.filters.network.rbac", "the source check must come first"
    rules = rbac["typed_config"]["rules"]
    assert rules["action"] == "ALLOW"
    [policy] = rules["policies"].values()
    [principal] = policy["principals"]
    ip = principal["direct_remote_ip"]
    assert ipaddress.ip_network(f"{ip['address_prefix']}/{ip['prefix_len']}") == ipaddress.ip_network(render.METRICS_SUBNET)
    assert http["name"] == "envoy.filters.network.http_connection_manager"


def test_metrics_listener_serves_three_get_paths_and_nothing_else(envoy):
    hcm_cfg = listeners(envoy)["metrics"]["filter_chains"][0]["filters"][1]["typed_config"]
    routes = hcm_cfg["route_config"]["virtual_hosts"][0]["routes"]
    *paths, fallback = routes
    assert {r["match"]["path"]: (r["route"]["cluster"], r["route"]["prefix_rewrite"]) for r in paths} == render.METRICS_ROUTES
    for r in paths:
        assert r["match"]["headers"] == [{"name": ":method", "string_match": {"exact": "GET"}}]
    assert fallback == {"match": {"prefix": "/"}, "direct_response": {"status": 404}}
    assert [f["name"] for f in hcm_cfg["http_filters"]] == ["envoy.filters.http.router"]


def test_every_request_is_sent_to_loki_without_its_query(envoy):
    seen = set()
    for item in envoy["static_resources"]["listeners"]:
        hcm = item.get("filter_chains", [{}])[0]["filters"][0]["typed_config"]
        if not any(f["name"] == "envoy.filters.http.ext_authz" for f in hcm.get("http_filters", [])):
            continue
        log, passed = [a for a in hcm["access_log"] if a["name"] == "envoy.access_loggers.open_telemetry"]
        assert log["filter"] == {"response_flag_filter": {"flags": ["UAEX"]}}  # refused by OPA, or OPA didn't answer
        config = log["typed_config"]
        fields = {v["key"]: v["value"]["string_value"] for v in config["attributes"]["values"]}
        assert (fields["agent"], fields["listener"]) == ("%DOWNSTREAM_PEER_URI_SAN%", item["name"])
        assert ("WQ" if item["name"] == "web" else "NQ") in fields["path"]  # a fetched page is logged whole (B350)
        # The allowed ones go in a stream of their own (B252). tests/test_request_log.py tries both for real.
        also = {v["key"]: v["value"]["string_value"] for v in passed["typed_config"]["attributes"]["values"]}
        assert {k: also[k] for k in fields} == fields and set(also) - set(fields) == {"milliseconds", "bytes_in", "bytes_out"}
        names = [x["typed_config"]["resource_attributes"]["values"][0]["value"]["string_value"] for x in (log, passed)]
        assert names == ["gateway", "gateway-allowed"]
        assert config["grpc_service"]["envoy_grpc"]["cluster_name"] == "alloy"
        seen.add(item["name"])
    assert seen == {"models", "egress", "services", "web"}
    address = clusters(envoy)["alloy"]["load_assignment"]["endpoints"][0]["lb_endpoints"][0]["endpoint"]["address"]
    assert address["socket_address"] == {"address": render.MAC, "port_value": 4317}


def test_metrics_clusters_reach_only_envoys_admin_and_opas_diagnostics(envoy):
    clusters = {c["name"]: c for c in envoy["static_resources"]["clusters"]}
    admin = clusters["envoy_admin"]["load_assignment"]["endpoints"][0]["lb_endpoints"][0]["endpoint"]["address"]
    assert admin["socket_address"] == {"address": "127.0.0.1", "port_value": render.ADMIN_PORT}
    opa = clusters["opa_diagnostics"]["load_assignment"]["endpoints"][0]["lb_endpoints"][0]["endpoint"]["address"]
    assert opa["socket_address"] == {"address": "opa", "port_value": render.OPA_DIAGNOSTIC_PORT}


def test_opa_serves_metrics_on_its_diagnostic_port_only():
    cmd = SERVICES["opa"]["command"]
    assert f"--diagnostic-addr=0.0.0.0:{render.OPA_DIAGNOSTIC_PORT}" in cmd
    assert "--addr=127.0.0.1:8181" in cmd, "OPA's API stays inside its own container"


def test_envoy_alone_joins_the_metrics_network():
    net = COMPOSE["networks"]["metrics"]
    assert net == {"name": render.METRICS_NETWORK, "external": True}
    on_metrics = [n for n, s in SERVICES.items() if "metrics" in s["networks"]]
    assert on_metrics == ["envoy"]


def test_litellm_reports_spend_to_prometheus():
    assert "prometheus" in render.litellm_config(REGISTRY)["litellm_settings"]["callbacks"]


# --- LiteLLM --------------------------------------------------------------------------------


def test_litellm_has_a_global_spend_cap_and_no_inline_keys():
    cfg = render.litellm_config(REGISTRY)
    # `max_budget` is ignored without a database, so it would only look like a cap (B239).
    assert "max_budget" not in cfg["litellm_settings"]
    assert cfg["router_settings"]["provider_budget_config"] == {"anthropic": {"budget_limit": 5.0, "time_period": "30d"}}
    claude = [m["litellm_params"]["model"] for m in cfg["model_list"] if m["model_name"] != "local"]
    assert claude and all(m.startswith("anthropic/") for m in claude), "a model from elsewhere needs its own limit"
    for model in cfg["model_list"]:
        key = model["litellm_params"].get("api_key")
        assert key is None or key.startswith("os.environ/"), "keys come from the environment only"
    assert cfg["model_list"][0]["model_name"] == "local", "local model first: devolve by default"


def test_every_claude_model_has_a_price_so_the_cap_counts_it():
    claude = [m for m in render.litellm_config(REGISTRY)["model_list"] if m["model_name"] != "local"]
    assert claude
    for model in claude:
        params = model["litellm_params"]
        assert 0 < params["input_cost_per_token"] < params["output_cost_per_token"], model["model_name"]


def test_litellm_has_room_to_load_and_a_health_check():
    svc = SERVICES["litellm"]
    assert svc["mem_limit"] == "2g", "it was killed while loading at 1g"
    assert "/health/liveliness" in svc["healthcheck"]["test"][-1]


def test_agent_budgets_cannot_exceed_the_cap():
    agents = {n: replace(a, claude_budget_usd_month=3.0) for n, a in REGISTRY.agents.items()}
    with pytest.raises(ValueError, match="over the"):
        render.litellm_config(replace(REGISTRY, agents=agents))


# --- kill switch ----------------------------------------------------------------------------


def test_kill_switch_round_trip(tmp_path):
    path = tmp_path / "killswitch" / "data.json"
    killswitch.set_state(path, engaged=True)
    assert killswitch.is_engaged(path)
    assert json.loads(path.read_text()) == {"engaged": True}
    killswitch.set_state(path, engaged=False)
    assert not killswitch.is_engaged(path)


@pytest.mark.parametrize("content", [None, "", "garbage", "{}", '{"engaged": "false"}', '{"engaged": 0}'])
def test_kill_switch_fails_closed(tmp_path, content):
    path = tmp_path / "data.json"
    if content is not None:
        path.write_text(content)
    assert killswitch.is_engaged(path), "anything but an explicit false must count as engaged"


def test_kill_switch_cli(tmp_path, capsys):
    path = tmp_path / "ks" / "data.json"
    assert killswitch.main(["on", "--file", str(path)]) == 0
    assert "ENGAGED" in capsys.readouterr().out


# --- trust directory ------------------------------------------------------------------------


def test_trust_dir_is_written_privately_and_only_for_an_endorsed_intermediate(tmp_path):
    root = SoftwareSigner()
    issuer = Issuer.start(root, REGISTRY, NOW)
    write_trust_dir(issuer, root.public_key(), tmp_path, NOW)
    current = tmp_path / "current"
    assert current.is_symlink() and not os.readlink(current).startswith("/"), "relative, for the container"
    assert {p.name for p in current.iterdir()} == set(FILES)
    assert all(p.stat().st_mode & 0o077 == 0 for p in current.iterdir())
    assert current.resolve().stat().st_mode & 0o077 == 0
    with pytest.raises(IdentityError):
        write_trust_dir(issuer, SoftwareSigner().public_key(), tmp_path / "other", NOW)


def test_appliance_server_key_is_p384(tmp_path):
    """B105: the appliance's server key is a software key, so it is P-384."""
    from cryptography.hazmat.primitives import serialization

    root = SoftwareSigner()
    issuer = Issuer.start(root, REGISTRY, NOW)
    write_trust_dir(issuer, root.public_key(), tmp_path, NOW)
    key = serialization.load_pem_private_key((tmp_path / "current" / "appliance.key").read_bytes(), None)
    assert key.curve.name == "secp384r1"


def test_rotation_swaps_current_atomically_and_keeps_two_sets(tmp_path):
    root = SoftwareSigner()
    issuer = Issuer.start(root, REGISTRY, NOW)
    made = [write_trust_dir(issuer, root.public_key(), tmp_path, NOW + timedelta(minutes=20 * i)) for i in range(4)]
    assert (tmp_path / "current").resolve() == made[-1].resolve()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("set-")) == [m.name for m in made[-2:]]
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".current-")]
    certs = {(m / "appliance.pem").read_bytes() for m in made[-2:]}
    assert len(certs) == 2, "every refresh issues a new server certificate"


def test_a_symlinked_trust_dir_is_refused(tmp_path):
    root = SoftwareSigner()
    issuer = Issuer.start(root, REGISTRY, NOW)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "trust").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        write_trust_dir(issuer, root.public_key(), tmp_path / "trust", NOW)


def test_envoy_has_the_node_identity_sds_requires(envoy):
    assert envoy["node"] == {"id": "appliance", "cluster": "appliance"}


def test_envoy_reads_certificates_through_sds_that_follows_current():
    secrets = render.sds_secrets()
    server = secrets["server.yaml"]["resources"][0]["tls_certificate"]
    ca = secrets["ca.yaml"]["resources"][0]["validation_context"]
    for ref in (server["certificate_chain"], server["private_key"], ca["trusted_ca"]):
        assert ref["filename"].startswith(f"{render.TRUST_DIR}/current/")
    assert server["watched_directory"] == ca["watched_directory"] == {"path": render.TRUST_DIR}


def test_only_known_services_get_server_certificates():
    issuer = Issuer.start(SoftwareSigner(), REGISTRY, NOW)
    from cryptography.hazmat.primitives.asymmetric import ec

    with pytest.raises(IdentityError):
        issue_system(issuer, "anything", ec.generate_private_key(ec.SECP256R1()).public_key(), NOW)


# --- compose topology -----------------------------------------------------------------------


DIGEST_PIN = re.compile(r"^[a-z0-9./-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")


@pytest.mark.parametrize("name", SERVICES)
def test_services_are_pinned_and_locked_down(name):
    svc = SERVICES[name]
    assert DIGEST_PIN.match(svc["image"]), name
    assert svc.get("cap_drop") == ["ALL"] and "no-new-privileges:true" in svc["security_opt"], name
    if name != "envoy":  # Envoy publishes the Mac's own pages, on 127.0.0.1 (B240, tests/test_pages.py)
        assert "ports" not in svc, f"{name}: only Envoy publishes anything to the Mac"
    for volume in svc.get("volumes", []):
        assert volume.endswith(":ro") and "docker.sock" not in volume, f"{name}: {volume}"


def test_agents_network_has_no_way_out():
    nets = COMPOSE["networks"]
    assert nets["agents"]["internal"] is True
    assert nets["control"]["internal"] is True
    assert "internal" not in nets["egress"]


def test_only_the_model_listener_waits_for_a_request_body():
    """A CONNECT request's body never ends, so waiting for it would hang every tunnel."""
    listeners = {li["name"]: li for li in render.envoy_config(REGISTRY, WATCHMAN)["static_resources"]["listeners"]}
    for name, reads_body in (("models", True), ("egress", False), ("services", False), ("web", False)):
        filters = listeners[name]["filter_chains"][0]["filters"][0]["typed_config"]["http_filters"]
        authz = filters[0]
        assert authz["name"] == "envoy.filters.http.ext_authz", "OPA is asked first"
        assert ("with_request_body" in authz["typed_config"]) is reads_body


def test_envoy_is_the_only_door_from_the_agents_network():
    on_agents = [n for n, s in SERVICES.items() if "agents" in s["networks"]]
    assert on_agents == ["envoy"]


def test_the_agents_network_uses_isolated_gateway_mode():
    options = COMPOSE["networks"]["agents"]["driver_opts"]
    assert options == {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
    assert COMPOSE["networks"]["agents"]["internal"] is True  # the mode only exists for these


def test_opa_cannot_reach_the_internet():
    assert SERVICES["opa"]["networks"] == ["control"]


def test_opa_watches_its_policy_and_asks_for_the_kill_switch():
    cmd = SERVICES["opa"]["command"]
    assert "--watch" in cmd and "/policy" in cmd and "/generated/opa" in cmd
    # B151: the switch is read afresh for every request, so OPA must have no copy of its own.
    assert "/state" not in cmd and not any("/state" in v for v in SERVICES["opa"]["volumes"])
    assert SERVICES["killswitch"]["networks"] == ["control"]
    assert "./state:/state:ro" in SERVICES["killswitch"]["volumes"], "the directory: the file is replaced, not edited"
    assert "--set=plugins.envoy_ext_authz_grpc.path=appliance/authz/allow" in cmd


@pytest.mark.parametrize("path", ["generated", "trust", "secrets", "state"])
def test_runtime_directories_are_git_ignored(path):
    out = subprocess.run(["git", "check-ignore", "-q", f"mac/appliance/{path}/x"], cwd=ROOT, check=False)
    assert out.returncode == 0


# --- the real tools, where available ----------------------------------------------------------


def test_rego_policy_passes_opa_test():
    opa = shutil.which("opa")
    if opa is None:
        if IN_CI:
            pytest.fail("opa must be installed in CI (scripts/install-ci-tools.sh)")
        pytest.skip("opa not installed (brew install opa)")
    proc = subprocess.run([opa, "test", "-v", str(APPLIANCE / "policy")], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "FAIL" not in proc.stdout


def _docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True, check=False).returncode == 0


@pytest.mark.parametrize("registry", [REGISTRY, BROKERED], ids=["today", "broker_gateway"])
def test_envoy_accepts_the_generated_config(tmp_path, registry):
    """Envoy's own validator, on the rendered config with real (test) certificates."""
    if not _docker_ok():
        if IN_CI:
            pytest.fail("docker must be available in CI to validate the Envoy config")
        pytest.skip("docker not available")
    root = SoftwareSigner()
    issuer = Issuer.start(root, REGISTRY, datetime.now(UTC))
    write_trust_dir(issuer, root.public_key(), tmp_path / "trust", datetime.now(UTC))
    for p in (tmp_path / "trust").rglob("*"):
        p.chmod(0o755 if p.is_dir() else 0o644)  # readable by Envoy's container user in this throwaway check
    (tmp_path / "trust").chmod(0o755)
    render.write(tmp_path / "generated", registry, WATCHMAN)
    (tmp_path / "broker").mkdir()
    (tmp_path / "broker" / "key.json").write_bytes(
        fetch.render_t212_for_envoy(b'{"api_key": "not-a-real-key", "api_secret": "not-a-real-secret"}'))
    image = SERVICES["envoy"]["image"]
    proc = subprocess.run(
        ["docker", "run", "--rm", "--network", "none",
         "-v", f"{tmp_path}/generated/envoy.yaml:/etc/envoy/envoy.yaml:ro",
         "-v", f"{tmp_path}/generated/sds:/etc/envoy/sds:ro",
         "-v", f"{tmp_path}/trust:/etc/appliance/trust:ro",
         "-v", f"{tmp_path}/broker:/etc/envoy/broker:ro",
         image, "--mode", "validate", "-c", "/etc/envoy/envoy.yaml"],
        capture_output=True, text=True, check=False, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-3000:]
