"""Render the inline appliance's configuration from the agent registry (decisions B7, B49).

One source of truth (config/agents.yaml) becomes three configurations:

- OPA data: each agent's egress allow-list, Claude budget and broker flag.
- Envoy: mutual TLS listeners for model calls (10001), outbound tunnels (10000) and the
  platform's own services (10002, B150), with every request checked by OPA, and one internal
  tunnel per broker host to the watchman's broker proxy (B32). Once `broker_gateway` is live in
  the registry, a fourth listener (10003, B163) reads each Trading 212 request and adds the key,
  and the agent's own tunnel to the broker is closed.
- LiteLLM: the local model and Claude, with a global monthly spend cap, and spend on
  Prometheus metrics (B101).

Envoy also has a plain-HTTP metrics listener (B101) on the `appliance-metrics` network,
which only the monitoring stack's Prometheus shares. It answers three exact GET paths
(Envoy's own stats, LiteLLM's and OPA's metrics) and refuses any caller outside that
network's subnet, so Prometheus never gets a route to a model or to OPA's API.

The Mac's own pages (B240) come in through Envoy too, on two more plain-HTTP listeners that Docker
publishes on 127.0.0.1. They pass on a fixed list of requests to the `pages` service, and refuse any
caller but Docker itself, so an agent can't use them.

    python -m agent_platform.appliance.render --out /Users/platform/appliance/generated \\
        --watchman-address <tailnet IP of the watchman>

The watchman's address is passed in at deploy time, so no tailnet address is committed.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
from pathlib import Path
from typing import Any

import yaml

from agent_platform import pages
from agent_platform.identity.registry import BROKER_HOSTS, MAIL_PORTS, Registry, load

MODEL_PORT = 10001
EGRESS_PORT = 10000
BROKER_PROXY_PORT = 3128
SERVICE_PORT = 10002
BROKER_PORT = 10003
WEB_PORT = 10004
# Pages one agent may ask for in a minute. An agent waits 3 seconds between pages (agents/web.py).
WEB_PER_MINUTE = 30
WEB_USER_AGENT = "agent-platform/1.0"
# Addresses that are never a public website: this machine, private and tailnet ranges, link-local and
# the reserved blocks. IPv4 only, because that is all the gateway looks up.
INSIDE_RANGES = (("0.0.0.0", 8), ("10.0.0.0", 8), ("100.64.0.0", 10), ("127.0.0.0", 8), ("169.254.0.0", 16),
                 ("172.16.0.0", 12), ("192.168.0.0", 16), ("198.18.0.0", 15), ("224.0.0.0", 3))
# The Mac's own loopback, as a container in Colima sees it.
MAC = "host.docker.internal"
LOCAL_MODEL_PORT = 8000
PLATFORMD_PORT = 8100
ALLOY_OTLP_PORT = 4317  # the monitoring stack's OpenTelemetry receiver (B101)

# The platform services (B103, B104, B150): the only routes on the service listener. Envoy
# routes nothing else there, and OPA checks the same list against the agent's `services`.
# (method, path the agent asks for, service, cluster, path upstream)
SERVICE_ROUTES = (
    ("GET", "/prometheus/api/v1/query", "metrics", "prometheus", "/api/v1/query"),
    ("GET", "/prometheus/api/v1/query_range", "metrics", "prometheus", "/api/v1/query_range"),
    ("GET", "/loki/api/v1/query", "logs", "loki", "/loki/api/v1/query"),
    ("GET", "/loki/api/v1/query_range", "logs", "loki", "/loki/api/v1/query_range"),
    ("GET", "/alertmanager/api/v2/alerts", "alerts", "alertmanager", "/api/v2/alerts"),
    # platformd checks a signature over the path as well, so these are never rewritten.
    ("GET", "/platform/journal/events", "journal", "platformd", "/platform/journal/events"),
    ("POST", "/platform/journal/events", "journal", "platformd", "/platform/journal/events"),
    ("POST", "/platform/notes", "notes", "platformd", "/platform/notes"),
    ("POST", "/platform/killswitch/engage", "killswitch-engage", "platformd", "/platform/killswitch/engage"),
)
SERVICE_CLUSTERS = {"prometheus": 9090, "loki": 3100, "alertmanager": 9093, "platformd": PLATFORMD_PORT}
TRUST_DIR = "/etc/appliance/trust"
# The issuer swaps TRUST_DIR/current to a new directory every refresh (B82). Envoy reads
# certificates through file-based SDS and watches TRUST_DIR, so it picks up the new set
# without a restart; polling covers file events that do not cross the VM's file share.
TRUST_CURRENT = f"{TRUST_DIR}/current"
SDS_DIR = "/etc/envoy/sds"

# The gateway's route to Trading 212 demo (B163). Exact paths: nothing else is routed or allowed.
BROKER_HOST = "demo.trading212.com"
BROKER_READS = (
    "/api/v0/equity/account/summary",
    "/api/v0/equity/positions",
    "/api/v0/equity/orders",
    "/api/v0/equity/history/orders",
)
BROKER_ORDER_PATH = "/api/v0/equity/orders/market"
# The one way an order may be written, byte for byte as investment.trading212 writes it. JSON lets
# a key appear twice, and two readers may then disagree about its value; this form can't.
BROKER_ORDER_BODY = (r'^\{"extendedHours":false,"quantity":(-?[0-9]{1,7}(?:\.[0-9]{1,10})?),'
                     r'"ticker":"([A-Za-z0-9_.]{1,40})"\}$')
# agent_platform.secrets.fetch writes the key here, in Envoy's own format, once the route is live.
BROKER_KEY_FILE = "/etc/envoy/broker/key.json"
BROKER_KEY_NAME = "trading212_demo"
SDS_POLL = "30s"
MAX_BODY_BYTES = 65536
# OPA is asked only when a tunnel opens, so two more things end one (B242). Envoy asks the kill
# switch's reader every second, and closes every tunnel unless the answer is exactly "off". And no
# tunnel lasts longer than this, whatever the switch says.
TUNNEL_LIFE = "120s"
SWITCH_OFF = b'{"engaged": false}'  # as mac/appliance/killswitch/serve.py writes it
SWITCH_CHECK = "killswitch_check"
SWITCH_CHECK_PORT = 9903  # inside Envoy's container only
OUTSIDE = "outside"
MAIL_OUT = "mail_out"  # the same, on a mail server's sending port (B346)
# Which agent's certificate a request came with, over anything the agent sent under that name.
CALLER_HEADER = {"header": {"key": "x-agent-id", "value": "%DOWNSTREAM_PEER_URI_SAN%"},
                 "append_action": "OVERWRITE_IF_EXISTS_OR_ADD"}

# Metrics (B101). The subnet is pinned by mac/monitoring/compose.yaml, which creates the
# network; Envoy's metrics listener accepts connections from that subnet only.
METRICS_PORT = 9902
METRICS_NETWORK = "appliance-metrics"
METRICS_SUBNET = "10.250.99.0/28"
# The Mac's own pages (B240). A request to a published port reaches Envoy from the gateway address of
# the one network that isn't internal, which mac/appliance/compose.yaml pins so it can be named here.
EGRESS_SUBNET = "10.250.97.0/28"
PUBLISHED_FROM = "10.250.97.1"
ADMIN_PORT = 9901
OPA_DIAGNOSTIC_PORT = 8282
KILLSWITCH_PORT = 8090
# Exact path Prometheus asks for -> (cluster, path upstream).
METRICS_ROUTES = {
    "/stats/prometheus": ("envoy_admin", "/stats/prometheus"),
    "/litellm/metrics": ("litellm", "/metrics/"),
    "/opa/metrics": ("opa_diagnostics", "/metrics"),
}


def opa_data(registry: Registry) -> dict[str, Any]:
    return {
        "agents": {
            a.name: {
                "egress": list(a.egress),
                "claude_budget_usd_month": a.claude_budget_usd_month,
                "broker": a.broker,
                "services": list(a.services),
                "gateway_fetch": a.gateway_fetch,
            }
            for a in registry.agents.values() if a.live  # to OPA, one that is off is unknown (B165)
        },
        "broker_hosts": sorted(BROKER_HOSTS),
        "mail_ports": MAIL_PORTS,
        "broker_gateway": {
            "live": registry.broker_gateway.live,
            "host": BROKER_HOST,
            "reads": list(BROKER_READS),
            "order_path": BROKER_ORDER_PATH,
            "order_body": BROKER_ORDER_BODY,
            "max_quantity": {t: float(q) for t, q in registry.broker_gateway.max_quantity.items()},
        },
        "service_routes": [
            {"method": method, "path": path, "service": name}
            for method, path, service, _, _ in SERVICE_ROUTES
            # The same route for both; platformd tells them apart, because it can read the request (B166).
            for name in ((service, "journal-own") if service == "journal" else (service,))
        ],
        # Model names OPA allows, from LiteLLM's own route list, so the policy is an
        # allow-list that can't drift from the routes (review finding L6).
        "models": {
            m["model_name"]: {"claude": m["litellm_params"]["model"].startswith("anthropic/")}
            for m in litellm_config(registry)["model_list"]
        },
    }


def _sds_ref(name: str, path: str) -> dict[str, Any]:
    return {
        "name": name,
        "sds_config": {
            "path_config_source": {"path": path, "poll_interval": SDS_POLL},
            "resource_api_version": "V3",
        },
    }


def sds_secrets() -> dict[str, dict[str, Any]]:
    """The two file-based SDS resources: Envoy's server certificate and the agent CA."""
    secret_type = "type.googleapis.com/envoy.extensions.transport_sockets.tls.v3.Secret"
    watched = {"path": TRUST_DIR}  # the swap of TRUST_DIR/current triggers a reload
    return {
        "server.yaml": {"resources": [{
            "@type": secret_type,
            "name": "appliance_server",
            "tls_certificate": {
                "certificate_chain": {"filename": f"{TRUST_CURRENT}/appliance.pem"},
                "private_key": {"filename": f"{TRUST_CURRENT}/appliance.key"},
                "watched_directory": watched,
            },
        }]},
        "ca.yaml": {"resources": [{
            "@type": secret_type,
            "name": "agent_ca",
            "validation_context": {
                "trusted_ca": {"filename": f"{TRUST_CURRENT}/intermediate.pem"},
                "watched_directory": watched,
            },
        }]},
    }


def _tls(registry: Registry) -> dict[str, Any]:
    """Downstream mutual TLS: only certificates from today's intermediate, agent IDs only."""
    return {
        "name": "envoy.transport_sockets.tls",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.transport_sockets.tls.v3.DownstreamTlsContext",
            "require_client_certificate": True,
            "common_tls_context": {
                "tls_params": {"tls_minimum_protocol_version": "TLSv1_3"},
                "tls_certificate_sds_secret_configs": [_sds_ref("appliance_server", f"{SDS_DIR}/server.yaml")],
                "combined_validation_context": {
                    "default_validation_context": {
                        "match_typed_subject_alt_names": [{
                            "san_type": "URI",
                            "matcher": {"prefix": f"spiffe://{registry.trust_domain}/agent/"},
                        }],
                    },
                    "validation_context_sds_secret_config": _sds_ref("agent_ca", f"{SDS_DIR}/ca.yaml"),
                },
            },
        },
    }


def _ext_authz(*, read_body: bool) -> dict[str, Any]:
    """Ask OPA about each request. Only the model and broker listeners read the body (for the
    model's name, and for the order): a CONNECT request has no end until the tunnel closes, so waiting for its body never finishes.
    """
    body = {"with_request_body": {"max_request_bytes": MAX_BODY_BYTES, "allow_partial_message": False}}
    return {
        "name": "envoy.filters.http.ext_authz",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.filters.http.ext_authz.v3.ExtAuthz",
            "transport_api_version": "V3",
            "failure_mode_allow": False,  # fail closed: OPA down means nothing gets through
            "include_peer_certificate": True,
            **(body if read_body else {}),
            "grpc_service": {"envoy_grpc": {"cluster_name": "opa"}, "timeout": "0.5s"},
        },
    }


def _router() -> dict[str, Any]:
    return {
        "name": "envoy.filters.http.router",
        "typed_config": {"@type": "type.googleapis.com/envoy.extensions.filters.http.router.v3.Router"},
    }


def request_log(listener: str, allowed: bool, *, query: bool = False) -> dict[str, Any]:
    """Send requests to Loki through Alloy: those OPA refused, or couldn't answer for (B157), or those
    it allowed (B252). Each has a stream of its own, so nothing that counts refusals sees the others.

    Envoy doesn't wait for it, so a refusal is still a refusal while monitoring is down. The
    path is sent without its query, which could hold anything. A tunnel is sent when it closes.
    A page the gateway fetches is the exception (B350): its whole address is what left the Mac.
    """
    def text(value: str) -> dict[str, str]:
        return {"string_value": value}

    fields = {
        "agent": "%DOWNSTREAM_PEER_URI_SAN%",
        "listener": listener,
        "method": "%REQ(:METHOD)%",
        "host": "%REQ(:AUTHORITY):200%",
        "path": "%PATH(WQ:PATH):2100%" if query else "%PATH(NQ:PATH):200%",
        "status": "%RESPONSE_CODE%",
        **({"milliseconds": "%DURATION%", "bytes_in": "%BYTES_RECEIVED%", "bytes_out": "%BYTES_SENT%"} if allowed else {}),
    }
    refused = {"response_flag_filter": {"flags": ["UAEX"]}}
    # Envoy has no "without this flag", so this reads the reason it gives for its answer.
    passed = {"extension_filter": {
        "name": "envoy.access_loggers.extension_filters.cel",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.access_loggers.filters.cel.v3.ExpressionFilter",
            "expression": "!(has(response.code_details) && response.code_details.startsWith('ext_authz_'))",
        },
    }}
    return {
        "name": "envoy.access_loggers.open_telemetry",
        "filter": passed if allowed else refused,
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.access_loggers.open_telemetry.v3.OpenTelemetryAccessLogConfig",
            "log_name": "allowed" if allowed else "refusals",
            "grpc_service": {"envoy_grpc": {"cluster_name": "alloy"}, "timeout": "5s"},
            "resource_attributes": {"values": [
                {"key": "service.name", "value": text("gateway-allowed" if allowed else "gateway")}]},
            "body": text("allowed" if allowed else "refused"),
            "attributes": {"values": [{"key": k, "value": text(v)} for k, v in fields.items()]},
        },
    }


def _internal_listener(name: str, *filters: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "internal_listener": {}, "filter_chains": [{"filters": list(filters)}]}


def _tcp_proxy(name: str, cluster: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": "envoy.filters.network.tcp_proxy",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.filters.network.tcp_proxy.v3.TcpProxy",
            "stat_prefix": name, "cluster": cluster, **extra,
        },
    }


def _gated_cluster(name: str) -> dict[str, Any]:
    """The way into an internal listener, open only while the kill switch says "off" (B242).

    Every tunnel passes through one of these. Envoy's health check is pointed at the kill switch
    instead of the next hop: an answer that isn't "off" closes the tunnels already open at the
    next check, and three checks with no answer do the same. Nothing outside Envoy has to act, so
    it works however the switch was turned on.
    """
    return {
        "name": name,
        "connect_timeout": "5s",
        "close_connections_on_host_health_failure": True,
        # Without this, Envoy uses a cluster whose every endpoint is unhealthy as if all were well.
        "common_lb_config": {"healthy_panic_threshold": {"value": 0}},
        "health_checks": [{
            "interval": "1s", "no_traffic_interval": "1s", "unhealthy_interval": "1s", "timeout": "1s",
            "unhealthy_threshold": 3, "healthy_threshold": 1,
            "http_health_check": {"host": "killswitch", "path": "/", "receive": [{"text": SWITCH_OFF.hex()}]},
        }],
        "load_assignment": {
            "cluster_name": name,
            "endpoints": [{"lb_endpoints": [{"endpoint": {
                "address": {"envoy_internal_address": {"server_listener_name": name}},
                "health_check_config": {
                    "address": {"socket_address": {"address": "127.0.0.1", "port_value": SWITCH_CHECK_PORT}}},
            }}]}],
        },
        "transport_socket": {
            "name": "envoy.transport_sockets.internal_upstream",
            "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.transport_sockets.internal_upstream.v3.InternalUpstreamTransport",
                "transport_socket": {
                    "name": "envoy.transport_sockets.raw_buffer",
                    "typed_config": {"@type": "type.googleapis.com/envoy.extensions.transport_sockets.raw_buffer.v3.RawBuffer"},
                },
            },
        },
    }


def _tunnel_to(host: str) -> dict[str, Any]:
    """Tell the `outside` listener which host a tunnel is for: the listed name, never the agent's text."""
    return {"envoy.filters.http.set_filter_state": {
        "@type": "type.googleapis.com/envoy.extensions.filters.http.set_filter_state.v3.Config",
        "on_request_headers": [{
            "object_key": "envoy.upstream.dynamic_host",
            "format_string": {"text_format_source": {"inline_string": host}},
            "shared_with_upstream": "ONCE",
        }],
    }}


def _hcm(stat_prefix: str, routes: list[dict], filters: list[dict], upgrade_connect: bool = False,
         query: bool = False) -> dict:
    config: dict[str, Any] = {
        "@type": "type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager",
        "stat_prefix": stat_prefix,
        "route_config": {"name": stat_prefix, "virtual_hosts": [{"name": stat_prefix, "domains": ["*"], "routes": routes}]},
        "http_filters": filters,
        "access_log": [{
            "name": "envoy.access_loggers.stdout",
            "typed_config": {"@type": "type.googleapis.com/envoy.extensions.access_loggers.stream.v3.StdoutAccessLog"},
        }, *(request_log(stat_prefix, allowed=a, query=query) for a in (False, True))],
    }
    if upgrade_connect:
        config["upgrade_configs"] = [{"upgrade_type": "CONNECT"}]
        config["http2_protocol_options"] = {"allow_connect": True}
        config["common_http_protocol_options"] = {"max_stream_duration": TUNNEL_LIFE}
    return {"name": "envoy.filters.network.http_connection_manager", "typed_config": config}


def _listener(name: str, port: int, hcm: dict, registry: Registry) -> dict:
    return {
        "name": name,
        "address": {"socket_address": {"address": "0.0.0.0", "port_value": port}},
        "filter_chains": [{"filters": [hcm], "transport_socket": _tls(registry)}],
    }


def _cluster(name: str, host: str, port: int, http2: bool = False) -> dict:
    cluster: dict[str, Any] = {
        "name": name,
        "type": "STRICT_DNS",
        "connect_timeout": "2s",
        "load_assignment": {
            "cluster_name": name,
            "endpoints": [{"lb_endpoints": [{"endpoint": {"address": {"socket_address": {"address": host, "port_value": port}}}}]}],
        },
    }
    if http2:
        cluster["typed_extension_protocol_options"] = {
            "envoy.extensions.upstreams.http.v3.HttpProtocolOptions": {
                "@type": "type.googleapis.com/envoy.extensions.upstreams.http.v3.HttpProtocolOptions",
                "explicit_http_config": {"http2_protocol_options": {}},
            }
        }
    return cluster


def _callers(name: str, address: str, prefix: int) -> dict[str, Any]:
    """Close the connection of any caller from outside this range, before reading what it sent."""
    return {
        "name": "envoy.filters.network.rbac",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.filters.network.rbac.v3.RBAC",
            "stat_prefix": f"{name}_rbac",
            "rules": {"action": "ALLOW", "policies": {name: {
                "permissions": [{"any": True}],
                "principals": [{"direct_remote_ip": {"address_prefix": address, "prefix_len": prefix}}],
            }}},
        },
    }


def pages_listener(name: str, port: int, allowed: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    """One door to the Mac's own pages (B240): these requests, to this name, from this Mac.

    No OPA check and no agent certificate, because the caller is a browser and not an agent. It
    keeps working while the kill switch is on, which is when the incident plan is wanted.
    """
    routes: list[dict[str, Any]] = [
        {"match": {"path": path, "headers": [{"name": ":method", "string_match": {"exact": method}}]},
         "route": {"cluster": f"pages_{name}", "timeout": "15s"}}
        for method, path in allowed
    ]
    return {
        "name": f"pages_{name}",
        "address": {"socket_address": {"address": "0.0.0.0", "port_value": port}},
        "filter_chains": [{"filters": [_callers(f"pages_{name}", PUBLISHED_FROM, 32), {
            "name": "envoy.filters.network.http_connection_manager",
            "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager",
                "stat_prefix": f"pages_{name}",
                "request_timeout": "15s",
                "server_header_transformation": "PASS_THROUGH",
                # Another website could point its own name at 127.0.0.1. Only ours is answered.
                "route_config": {"name": f"pages_{name}", "virtual_hosts": [
                    {"name": f"pages_{name}", "domains": [f"localhost:{port}"], "routes": routes}]},
                "http_filters": [_router()],
            },
        }]}],
    }


def front_door_listener(address: str) -> dict[str, Any]:
    """The one address, with the sign-in in front (B365). Authelia says who is signed in, for every
    request but its own pages. Behind it is the one app (B380).
    """
    check = {
        "name": "envoy.filters.http.ext_authz",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.filters.http.ext_authz.v3.ExtAuthz",
            "transport_api_version": "V3",
            "failure_mode_allow": False,  # fail closed: no sign-in service means nothing gets through
            "http_service": {
                "path_prefix": "/authelia/api/authz/ext-authz/",
                "server_uri": {"uri": "http://authelia:9091", "cluster": "authelia", "timeout": "5s"},
                "authorization_request": {"allowed_headers": {"patterns": [
                    {"exact": name} for name in ("accept", "cookie", "x-forwarded-for", "x-forwarded-proto")]}},
                "authorization_response": {"allowed_client_headers": {"patterns": [
                    {"exact": name} for name in ("location", "set-cookie", "content-type")]}},
            },
        },
    }
    own = {"envoy.filters.http.ext_authz": {
        "@type": "type.googleapis.com/envoy.extensions.filters.http.ext_authz.v3.ExtAuthzPerRoute", "disabled": True}}
    routes: list[dict[str, Any]] = [
        {"match": {"path_separated_prefix": "/authelia"}, "route": {"cluster": "authelia", "timeout": "30s"},
         "typed_per_filter_config": own},
        # The pages answer only to their own name.
        # An order is passed on only if the browser says it came from the app's own address.
        *({"match": {"path": path, "headers": [{"name": ":method", "string_match": {"exact": method}},
                                               *([{"name": "origin", "string_match": {"exact": f"https://{address}"}}]
                                                 if method == "POST" else [])]},
           "route": {"cluster": "pages_app", "timeout": "15s", "host_rewrite_literal": f"localhost:{pages.APP_PORT}"}}
          for method, path in pages.APP_ROUTES),
    ]
    return {
        "name": "front_door",
        "address": {"socket_address": {"address": "0.0.0.0", "port_value": pages.FRONT_DOOR_PORT}},
        "filter_chains": [{"filters": [_callers("front_door", PUBLISHED_FROM, 32), {
            "name": "envoy.filters.network.http_connection_manager",
            "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager",
                "stat_prefix": "front_door",
                "request_timeout": "30s",
                "normalize_path": True,
                "merge_slashes": True,
                "path_with_escaped_slashes_action": "REJECT_REQUEST",
                "route_config": {"name": "front_door", "virtual_hosts": [
                    {"name": "front_door", "domains": [address, f"{address}:443"], "routes": routes}]},
                "http_filters": [check, _router()],
            },
        }]}],
    }


def pages_cluster(name: str, port: int) -> dict[str, Any]:
    few = {"max_connections": 4, "max_pending_requests": 64}  # the service has 64 MB and one user
    return {**_cluster(f"pages_{name}", "pages", port), "circuit_breakers": {"thresholds": [few]}}


def metrics_listener() -> dict[str, Any]:
    """Plain HTTP for Prometheus: three exact GET paths, callers from the metrics subnet only.

    No OPA check and no agent certificate: nothing here reaches a model, OPA's API or the
    internet, and the scrape must keep working while the kill switch is engaged.
    """
    net = ipaddress.ip_network(METRICS_SUBNET)
    get_only = [{"name": ":method", "string_match": {"exact": "GET"}}]
    routes: list[dict[str, Any]] = [
        {"match": {"path": path, "headers": get_only},
         "route": {"cluster": cluster, "prefix_rewrite": upstream, "timeout": "10s"}}
        for path, (cluster, upstream) in METRICS_ROUTES.items()
    ]
    routes.append({"match": {"prefix": "/"}, "direct_response": {"status": 404}})
    return {
        "name": "metrics",
        "address": {"socket_address": {"address": "0.0.0.0", "port_value": METRICS_PORT}},
        "filter_chains": [{"filters": [
            _callers("metrics", str(net.network_address), net.prefixlen),
            {
                "name": "envoy.filters.network.http_connection_manager",
                "typed_config": {
                    "@type": "type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager",
                    "stat_prefix": "metrics",
                    "route_config": {"name": "metrics", "virtual_hosts": [{"name": "metrics", "domains": ["*"], "routes": routes}]},
                    "http_filters": [_router()],
                },
            },
        ]}],
    }


def service_routes() -> list[dict[str, Any]]:
    """One exact method and path per route; anything else is 404 even if OPA allowed it."""
    routes: list[dict[str, Any]] = [
        {"match": {"path": path, "headers": [{"name": ":method", "string_match": {"exact": method}}]},
         "route": {"cluster": cluster, "timeout": "30s",
                   **({"prefix_rewrite": upstream} if upstream != path else {})},
         # Only for platformd's log of refusals (B188). Who a caller is rests on its signature (B150).
         **({"request_headers_to_add": [CALLER_HEADER]} if cluster == "platformd" else {})}
        for method, path, _, cluster, upstream in SERVICE_ROUTES
    ]
    return [*routes, {"match": {"prefix": "/"}, "direct_response": {"status": 404}}]


def broker_listener_name(host: str) -> str:
    return "broker_" + host.replace(".", "_")


def _broker_credential() -> dict[str, Any]:
    """Add the key after OPA has said yes, over anything the agent sent in its place."""
    return {
        "name": "envoy.filters.http.credential_injector",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.filters.http.credential_injector.v3.CredentialInjector",
            "overwrite": True,
            "allow_request_without_credential": False,
            "credential": {
                "name": "envoy.http.injected_credentials.generic",
                "typed_config": {
                    "@type": "type.googleapis.com/envoy.extensions.http.injected_credentials.generic.v3.Generic",
                    "credential": _sds_ref(BROKER_KEY_NAME, BROKER_KEY_FILE),
                    "header": "Authorization",
                },
            },
        },
    }


def _local_ratelimit(extra: dict[str, Any]) -> dict[str, Any]:
    return {
        "@type": "type.googleapis.com/envoy.extensions.filters.http.local_ratelimit.v3.LocalRateLimit",
        "stat_prefix": "broker_orders", **extra,
    }


def broker_routes(max_orders_per_day: int) -> list[dict[str, Any]]:
    """Trading 212's reads and, if any are allowed, its market orders. Never a retry: an order
    has no ID of its own, so sending it twice can place it twice (C1)."""
    def exact(method: str, path: str) -> dict[str, Any]:
        return {"path": path, "headers": [{"name": ":method", "string_match": {"exact": method}}]}

    action = {"cluster": "broker_api", "timeout": "30s", "host_rewrite_literal": BROKER_HOST}
    routes: list[dict[str, Any]] = [{"match": exact("GET", path), "route": action} for path in BROKER_READS]
    if max_orders_per_day:
        everything = {"default_value": {"numerator": 100, "denominator": "HUNDRED"}}
        routes.append({
            "match": exact("POST", BROKER_ORDER_PATH),
            "route": action,
            "typed_per_filter_config": {"envoy.filters.http.local_ratelimit": _local_ratelimit({
                # Counted in Envoy's memory, so a restart starts the day again.
                "token_bucket": {"max_tokens": max_orders_per_day, "tokens_per_fill": max_orders_per_day,
                                 "fill_interval": "86400s"},
                "filter_enabled": everything, "filter_enforced": everything,
            })},
        })
    return [*routes, {"match": {"prefix": "/"}, "direct_response": {"status": 404}}]


def broker_api_cluster() -> dict[str, Any]:
    """Our own TLS to Trading 212, checked against its public certificate, inside the tunnel
    through the watchman (B32). So the watchman's proxy still sees only the host's name."""
    return {
        "name": "broker_api",
        "connect_timeout": "10s",
        "load_assignment": {
            "cluster_name": "broker_api",
            "endpoints": [{"lb_endpoints": [{"endpoint": {"address": {
                "envoy_internal_address": {"server_listener_name": broker_listener_name(BROKER_HOST)}
            }}}]}],
        },
        "transport_socket": _public_tls(BROKER_HOST),
    }


def _public_tls(host: str) -> dict[str, Any]:
    """Our own TLS to a public host, checked against its certificate and its name."""
    return {
        "name": "envoy.transport_sockets.tls",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.transport_sockets.tls.v3.UpstreamTlsContext",
            "sni": host,
            "common_tls_context": {
                "tls_params": {"tls_minimum_protocol_version": "TLSv1_2"},
                "validation_context": {
                    "trusted_ca": {"filename": "/etc/ssl/certs/ca-certificates.crt"},
                    "match_typed_subject_alt_names": [{"san_type": "DNS", "matcher": {"exact": host}}],
                },
            },
        },
    }


# The names fetched pages are looked up under, kept apart from the tunnels' cache.
# Inside addresses are dropped from every answer, not only the first one, so a failed connection
# can never fall back to one.
WEB_DNS = {"name": "web_dns", "dns_lookup_family": "V4_ONLY", "max_hosts": 256,
           "resolved_address_filter": {"ranges": [{"address_prefix": a, "prefix_len": n} for a, n in INSIDE_RANGES]}}


def web_cluster() -> dict[str, Any]:
    """One way out for fetched pages. Each connection is checked against the certificate of the
    name it was asked for, and the listener only lets listed names this far."""
    return {
        "name": "web",
        "connect_timeout": "5s",
        "lb_policy": "CLUSTER_PROVIDED",
        "cluster_type": {
            "name": "envoy.clusters.dynamic_forward_proxy",
            "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.clusters.dynamic_forward_proxy.v3.ClusterConfig",
                "dns_cache_config": WEB_DNS,
            },
        },
        "typed_extension_protocol_options": {
            "envoy.extensions.upstreams.http.v3.HttpProtocolOptions": {
                "@type": "type.googleapis.com/envoy.extensions.upstreams.http.v3.HttpProtocolOptions",
                "upstream_http_protocol_options": {"auto_sni": True, "auto_san_validation": True},
                "explicit_http_config": {"http_protocol_options": {}},
            }
        },
        "transport_socket": {
            "name": "envoy.transport_sockets.tls",
            "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.transport_sockets.tls.v3.UpstreamTlsContext",
                "common_tls_context": {
                    "tls_params": {"tls_minimum_protocol_version": "TLSv1_2"},
                    "validation_context": {"trusted_ca": {"filename": "/etc/ssl/certs/ca-certificates.crt"}},
                },
            },
        },
    }


def _only_public_addresses() -> list[dict[str, Any]]:
    """Look the site's name up, then refuse it if the answer is an address on the inside. So a
    listed name that someone points inwards gets no connection at all."""
    lookup = {"name": "envoy.filters.http.dynamic_forward_proxy", "typed_config": {
        "@type": "type.googleapis.com/envoy.extensions.filters.http.dynamic_forward_proxy.v3.FilterConfig",
        "dns_cache_config": WEB_DNS, "save_upstream_address": True,
    }}
    refuse = {"name": "envoy.filters.http.rbac", "typed_config": {
        "@type": "type.googleapis.com/envoy.extensions.filters.http.rbac.v3.RBAC",
        "rules": {"action": "DENY", "policies": {"inside": {
            "principals": [{"any": True}],
            "permissions": [{"matcher": {
                "name": "envoy.rbac.matchers.upstream_ip_port",
                "typed_config": {
                    "@type": "type.googleapis.com/envoy.extensions.rbac.matchers.upstream_ip_port.v3.UpstreamIpPortMatcher",
                    "upstream_ip": {"address_prefix": address, "prefix_len": length},
                },
            }} for address, length in INSIDE_RANGES],
        }}},
    }}
    return [lookup, refuse]


def web_listener(hosts: list[str], registry: Registry) -> dict[str, Any]:
    """Pages the gateway fetches (B350). The agent says which listed site and which page; Envoy
    makes the connection itself, so OPA and the log see everything that leaves.

    One virtual host for each site, so the request can only go to the site it names. Nothing the
    agent sent goes on but the address: OPA refuses other headers, and the rest are set here.
    """
    per_agent = {
        "name": "envoy.filters.http.local_ratelimit",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.filters.http.local_ratelimit.v3.LocalRateLimit",
            "stat_prefix": "web",
            # Every descriptor without a value here is given a bucket of its own: one per agent's box.
            "token_bucket": {"max_tokens": 10000, "tokens_per_fill": 10000, "fill_interval": "60s"},
            "descriptors": [{"entries": [{"key": "remote_address"}],
                             "token_bucket": {"max_tokens": WEB_PER_MINUTE, "tokens_per_fill": WEB_PER_MINUTE,
                                              "fill_interval": "60s"}}],
            "rate_limits": [{"actions": [{"remote_address": {}}]}],
            "filter_enabled": {"default_value": {"numerator": 100, "denominator": "HUNDRED"}},
            "filter_enforced": {"default_value": {"numerator": 100, "denominator": "HUNDRED"}},
        },
    }
    router = _router()
    router["typed_config"]["suppress_envoy_headers"] = True
    # A page is asked for with no body. A body of unannounced length arrives after OPA has been
    # asked, so it is turned away here.
    no_body = {"name": "envoy.filters.http.lua", "typed_config": {
        "@type": "type.googleapis.com/envoy.extensions.filters.http.lua.v3.Lua",
        "default_source_code": {"inline_string": (
            "function envoy_on_request(h)\n"
            "  if h:body() then h:respond({[':status'] = '403'}, '') end\n"
            "end\n")}}}
    hcm = _hcm("web", [], [_ext_authz(read_body=False), no_body, per_agent, *_only_public_addresses(), router],
               query=True)
    config = hcm["typed_config"]
    # Without a route, Envoy answers before it asks OPA, and a refusal would go unlogged and uncounted.
    nowhere = {"match": {"prefix": "/"}, "direct_response": {"status": 403}}
    config["route_config"]["virtual_hosts"] = [{
        "name": "web_" + h, "domains": [h],
        "routes": [{
            "match": {"prefix": "/", "headers": [{"name": ":method", "string_match": {"exact": "GET"}}]},
            "route": {"cluster": "web", "timeout": "30s"},
            "request_headers_to_add": [{"header": {"key": "user-agent", "value": WEB_USER_AGENT},
                                        "append_action": "OVERWRITE_IF_EXISTS_OR_ADD"},
                                       {"header": {"key": "accept-encoding", "value": "identity"},
                                        "append_action": "OVERWRITE_IF_EXISTS_OR_ADD"}],
            "request_headers_to_remove": ["x-forwarded-proto", "x-request-id"],
        }, nowhere],
    } for h in hosts] + [{"name": "web_unlisted", "domains": ["*"], "routes": [nowhere]}]
    config["generate_request_id"] = False
    # So the agent can tell the gateway's refusal from a site's.
    config["local_reply_config"] = {"mappers": [{
        "filter": {"status_code_filter": {"comparison": {
            "op": "GE", "value": {"default_value": 400, "runtime_key": "web_local_reply"}}}},
        "headers_to_add": [{"header": {"key": "x-gateway", "value": "refused"}}],
    }]}
    return _listener("web", WEB_PORT, hcm, registry)


def envoy_config(registry: Registry, watchman_address: str, app_address: str = "") -> dict[str, Any]:
    ipaddress.ip_address(watchman_address)  # refuse names and typos
    if app_address and not pages.APP_ADDRESS.fullmatch(app_address):
        raise ValueError("app_address is the Mac's full name on the private network, such as hub7.tail1234.ts.net")
    egress_hosts = sorted({h for a in registry.agents.values() for h in a.egress})
    broker_hosts = [h for h in egress_hosts if h in BROKER_HOSTS]
    gateway = registry.broker_gateway
    if gateway.live and BROKER_HOST not in broker_hosts:
        raise ValueError(f"broker_gateway is live, but no agent may reach {BROKER_HOST}")

    dns_cache = {
        "name": "egress_dns",
        "dns_lookup_family": "V4_ONLY",
        "max_hosts": 256,
    }
    egress_routes: list[dict] = [
        {
            "match": {"connect_matcher": {}, "headers": [{"name": ":authority", "string_match": {"exact": f"{h}:443"}}]},
            "route": {"cluster": broker_listener_name(h), "upgrade_configs": [{"upgrade_type": "CONNECT", "connect_config": {}}]},
        }
        for h in broker_hosts
    ]
    if gateway.live:
        # No way round it. OPA refuses these too (B163).
        egress_routes = [{
            "match": {"connect_matcher": {}, "headers": [{"name": ":authority", "string_match": {"prefix": h}}]},
            "direct_response": {"status": 403},
        } for h in sorted(BROKER_HOSTS)]
    egress_routes += [{
        "match": {"connect_matcher": {}, "headers": [
            {"name": ":authority", "string_match": {"exact": f"{h}:{MAIL_PORTS.get(h, 443)}"}}]},
        "route": {"cluster": MAIL_OUT if h in MAIL_PORTS else OUTSIDE,
                  "upgrade_configs": [{"upgrade_type": "CONNECT", "connect_config": {}}]},
        "typed_per_filter_config": _tunnel_to(h),
    } for h in egress_hosts if h not in BROKER_HOSTS]
    # OPA has refused anything else already; this is for the day it doesn't.
    egress_routes.append({"match": {"connect_matcher": {}}, "direct_response": {"status": 403}})

    listeners = [
        _listener(
            "models", MODEL_PORT,
            _hcm("models", [{
                # Token counts for the local model come from its own server (B113).
                "match": {"path": "/tokenize"},
                "route": {"cluster": "local_model", "timeout": "30s"},
            }, {
                "match": {"prefix": "/"},
                "route": {"cluster": "litellm", "timeout": "300s"},
                "request_headers_to_add": [CALLER_HEADER],
            }], [_ext_authz(read_body=True), _router()]),
            registry,
        ),
        _listener(
            "egress", EGRESS_PORT,
            _hcm("egress", egress_routes, [
                _ext_authz(read_body=False),
                {
                    "name": "envoy.filters.http.set_filter_state",
                    "typed_config": {
                        "@type": "type.googleapis.com/envoy.extensions.filters.http.set_filter_state.v3.Config",
                    },
                },
                _router(),
            ], upgrade_connect=True),
            registry,
        ),
    ]
    web_hosts = sorted({h for a in registry.agents.values() if a.gateway_fetch for h in a.egress})
    listeners.append(web_listener(web_hosts, registry))
    listeners.append(_listener(
        "services", SERVICE_PORT, _hcm("services", service_routes(), [_ext_authz(read_body=False), _router()]), registry))
    if gateway.live:
        listeners.append(_listener("broker", BROKER_PORT, _hcm("broker", broker_routes(gateway.max_orders_per_day), [
            _ext_authz(read_body=True),
            {"name": "envoy.filters.http.local_ratelimit", "typed_config": _local_ratelimit({})},
            _broker_credential(),
            _router(),
        ]), registry))
    listeners.append(metrics_listener())
    listeners += [pages_listener(name, port, allowed) for name, (port, allowed) in pages.DOORS.items()]
    if app_address:
        listeners.append(front_door_listener(app_address))
    # Every tunnel goes through an internal listener, because that is where the kill switch cuts it.
    # The check needs an IP address and the reader has only a name, so it goes by Envoy's loopback.
    listeners.append({
        "name": SWITCH_CHECK,
        "address": {"socket_address": {"address": "127.0.0.1", "port_value": SWITCH_CHECK_PORT}},
        "filter_chains": [{"filters": [_tcp_proxy(SWITCH_CHECK, "killswitch")]}],
    })
    mail_ports = sorted({MAIL_PORTS[h] for h in egress_hosts if h in MAIL_PORTS})
    ways_out = [(OUTSIDE, 443)] + [(MAIL_OUT, port) for port in mail_ports]
    if len(mail_ports) > 1:
        raise ValueError("every mail server must use the same sending port")
    for name, port in ways_out:
        listeners.append(_internal_listener(name, {
            "name": "envoy.filters.network.sni_dynamic_forward_proxy",
            "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.filters.network.sni_dynamic_forward_proxy.v3.FilterConfig",
                "port_value": port,
                "dns_cache_config": dns_cache,
            },
        }, _tcp_proxy(name, "egress_forward")))
    # One per broker host: it opens a CONNECT tunnel to that exact host through the watchman's
    # broker proxy, so the broker sees OCI's fixed address (B32).
    for h in broker_hosts:
        listeners.append(_internal_listener(broker_listener_name(h), _tcp_proxy(
            broker_listener_name(h), "watchman_broker_proxy", tunneling_config={"hostname": f"{h}:443"})))

    clusters = [
        _cluster("opa", "opa", 9191, http2=True),
        _cluster("litellm", "litellm", 4000),
        *(pages_cluster(name, port) for name, (port, _) in pages.DOORS.items()),
        pages_cluster("app", pages.APP_PORT),
        _cluster("envoy_admin", "127.0.0.1", ADMIN_PORT),
        _cluster("killswitch", "killswitch", KILLSWITCH_PORT),
        _cluster("opa_diagnostics", "opa", OPA_DIAGNOSTIC_PORT),
        _cluster("local_model", MAC, LOCAL_MODEL_PORT),
        *(_cluster(name, MAC, port) for name, port in SERVICE_CLUSTERS.items()),
        _cluster("alloy", MAC, ALLOY_OTLP_PORT, http2=True),
        _cluster("watchman_broker_proxy", watchman_address, BROKER_PROXY_PORT),
        {
            "name": "egress_forward",
            "connect_timeout": "5s",
            "lb_policy": "CLUSTER_PROVIDED",
            "cluster_type": {
                "name": "envoy.clusters.dynamic_forward_proxy",
                "typed_config": {
                    "@type": "type.googleapis.com/envoy.extensions.clusters.dynamic_forward_proxy.v3.ClusterConfig",
                    "dns_cache_config": dns_cache,
                },
            },
        },
    ]
    clusters += [_gated_cluster(name) for name in (*(n for n, _ in ways_out), *map(broker_listener_name, broker_hosts))]

    clusters.append(web_cluster())
    if app_address:
        clusters.append(_cluster("authelia", "authelia", 9091))
    if gateway.live:
        clusters.append(broker_api_cluster())

    return {
        # File-based SDS needs a node identity, even with no control plane.
        "node": {"id": "appliance", "cluster": "appliance"},
        "bootstrap_extensions": [{
            "name": "envoy.bootstrap.internal_listener",
            "typed_config": {"@type": "type.googleapis.com/envoy.extensions.bootstrap.internal_listener.v3.InternalListener"},
        }],
        "static_resources": {"listeners": listeners, "clusters": clusters},
        "admin": {"address": {"socket_address": {"address": "127.0.0.1", "port_value": ADMIN_PORT}}},
    }


# US dollars per token, from https://platform.claude.com/docs/en/about-claude/pricing (22 Dec 2026).
# LiteLLM's bundled price list is older than these models. Without a price it counts a call as
# free, so the monthly cap would never trip. It normally downloads a newer list when it starts;
# these make the cap work even when that download fails. Update them with the model names.
CLAUDE_SONNET = "anthropic/claude-sonnet-5-5"
CLAUDE_SONNET_PRICES = {
    "input_cost_per_token": 2e-06,
    "output_cost_per_token": 1e-05,
    "cache_creation_input_token_cost": 2.5e-06,
    "cache_read_input_token_cost": 1e-07,
}
CLAUDE_HAIKU_PRICES = {
    "input_cost_per_token": 1e-07,
    "output_cost_per_token": 5e-07,
    "cache_creation_input_token_cost": 1.25e-07,
    "cache_read_input_token_cost": 1e-08,
    # Prompts over 100,000 tokens cost five times as much.
    "input_cost_per_token_above_100k_tokens": 5e-07,
    "output_cost_per_token_above_100k_tokens": 2.5e-06,
    "cache_creation_input_token_cost_above_100k_tokens": 6.25e-07,
    "cache_read_input_token_cost_above_100k_tokens": 5e-08,
}


def litellm_config(registry: Registry, monthly_cap_usd: float = 5.0) -> dict[str, Any]:
    """Local model first; Claude only through the Anthropic key from the environment."""
    total = sum(a.claude_budget_usd_month for a in registry.agents.values())
    if total > monthly_cap_usd:
        raise ValueError(f"agent Claude budgets add up to ${total}, over the ${monthly_cap_usd} cap")
    return {
        "model_list": [
            {
                "model_name": "local",
                "litellm_params": {"model": "hosted_vllm/local", "api_base": f"http://{MAC}:{LOCAL_MODEL_PORT}/v1"},
            },
            {
                "model_name": "claude-sonnet",
                "litellm_params": {
                    "model": CLAUDE_SONNET, "api_key": "os.environ/ANTHROPIC_API_KEY",
                    **CLAUDE_SONNET_PRICES,
                },
            },
            {
                "model_name": "claude-haiku",
                "litellm_params": {
                    "model": "anthropic/claude-haiku-5-5", "api_key": "os.environ/ANTHROPIC_API_KEY",
                    **CLAUDE_HAIKU_PRICES,
                },
            },
        ],
        "litellm_settings": {
            "drop_params": True,
            "telemetry": False,
            # Spend and request counters on /metrics (B101). They need no database: the
            # spend counter adds each response's cost as it happens.
            "callbacks": ["prometheus"],
        },
        # The cap (B50, B239). LiteLLM's `max_budget` is only enforced with a database, so it did nothing
        # here. This one counts in memory, and starts again from zero when LiteLLM restarts.
        "router_settings": {
            "provider_budget_config": {"anthropic": {"budget_limit": monthly_cap_usd, "time_period": "30d"}},
        },
        "general_settings": {
            "disable_spend_logs": False,
            # Newer versions refuse to start without a password of their own. Envoy is the only way in, and
            # it has already checked the caller's certificate and asked OPA (B49).
            "dangerously_permit_weak_or_unset_master_key": True,
        },
    }


def write(out: Path, registry: Registry, watchman_address: str, app_address: str = "") -> list[Path]:
    (out / "opa").mkdir(parents=True, exist_ok=True)
    (out / "sds").mkdir(parents=True, exist_ok=True)
    files = {
        **{out / "sds" / name: yaml.safe_dump(doc, sort_keys=False) for name, doc in sds_secrets().items()},
        out / "opa" / "data.json": json.dumps(opa_data(registry), indent=2, sort_keys=True),
        out / "envoy.yaml": yaml.safe_dump(envoy_config(registry, watchman_address, app_address), sort_keys=False),
        out / "litellm.yaml": yaml.safe_dump(litellm_config(registry), sort_keys=False),
    }
    for path, text in files.items():
        path.write_text(text)
    return list(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.appliance.render")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--watchman-address", required=True)
    parser.add_argument("--registry", type=Path, default=None, help="agents.yaml, or the deployed agents.json")
    parser.add_argument("--app-address", default="", help="the Mac's name on the private network; without it there is no sign-in door")
    args = parser.parse_args(argv)
    registry = load(args.registry) if args.registry else load()
    for path in write(args.out, registry, args.watchman_address, args.app_address):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
