package appliance.authz_test

import rego.v1

import data.appliance.authz

agents := {
	"news": {"egress": ["feeds.example.org"], "claude_budget_usd_month": 0, "broker": false, "services": ["journal-own"]},
	"research": {"egress": [], "claude_budget_usd_month": 2, "broker": false, "services": []},
	"execution": {"egress": ["demo.trading212.com"], "claude_budget_usd_month": 0, "broker": true, "services": []},
	"ops": {"egress": [], "claude_budget_usd_month": 1, "broker": false, "services": ["metrics", "logs", "alerts", "journal", "notes", "killswitch-engage"]},
	"rogue": {"egress": ["demo.trading212.com"], "claude_budget_usd_month": 0, "broker": false, "services": []},
}

broker_hosts := ["demo.trading212.com", "live.trading212.com"]

models := {"local": {"claude": false}, "claude-sonnet": {"claude": true}}

# What the kill switch's reader answers.
off := {"status_code": 200, "body": {"engaged": false}}

on := {"status_code": 200, "body": {"engaged": true}}

connect(agent, host) := {"attributes": {
	"source": {"principal": sprintf("spiffe://platform/agent/%s", [agent])},
	"destination": {"address": {"socketAddress": {"portValue": 10000}}},
	"request": {"http": {"method": "CONNECT", "host": host, "path": ""}},
}}

model(agent, name) := {
	"attributes": {
		"source": {"principal": sprintf("spiffe://platform/agent/%s", [agent])},
		"destination": {"address": {"socketAddress": {"portValue": 10001}}},
		"request": {"http": {"method": "POST", "host": "appliance", "path": "/v1/chat/completions"}},
	},
	"parsed_body": {"model": name},
}

test_agent_reaches_its_allowed_host if {
	authz.allow with input as connect("news", "feeds.example.org:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_agent_cannot_reach_other_hosts if {
	not authz.allow with input as connect("news", "evil.example.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_only_port_443 if {
	not authz.allow with input as connect("news", "feeds.example.org:22")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

mail_ports := {"smtp.gmail.com": 465}

posting := {"mailgate": {"egress": ["smtp.gmail.com", "graph.microsoft.com"], "claude_budget_usd_month": 0, "broker": false, "services": ["journal-own"]}}

test_a_mail_server_is_reached_on_its_sending_port if {
	authz.allow with input as connect("mailgate", "smtp.gmail.com:465")
		with data.agents as posting with data.mail_ports as mail_ports with data.broker_hosts as broker_hosts with http.send as off
}

test_a_mail_server_is_not_reached_on_any_other_port if {
	every port in ["443", "993", "25", "587"] {
		not authz.allow with input as connect("mailgate", sprintf("smtp.gmail.com:%s", [port]))
			with data.agents as posting with data.mail_ports as mail_ports with data.broker_hosts as broker_hosts with http.send as off
	}
}

test_the_sending_port_opens_no_other_host if {
	not authz.allow with input as connect("mailgate", "graph.microsoft.com:465")
		with data.agents as posting with data.mail_ports as mail_ports with data.broker_hosts as broker_hosts with http.send as off
}

test_another_agent_cannot_reach_the_mail_server if {
	not authz.allow with input as connect("news", "smtp.gmail.com:465")
		with data.agents as agents with data.mail_ports as mail_ports with data.broker_hosts as broker_hosts with http.send as off
}

test_execution_reaches_the_broker if {
	authz.allow with input as connect("execution", "demo.trading212.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_research_never_reaches_the_broker if {
	not authz.allow with input as connect("research", "demo.trading212.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_broker_host_needs_broker_access_even_if_listed if {
	not authz.allow with input as connect("rogue", "demo.trading212.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_unknown_agent_is_refused if {
	not authz.allow with input as connect("intruder", "feeds.example.org:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_missing_principal_is_refused if {
	not authz.allow with input as {"attributes": {"request": {"http": {"method": "CONNECT", "host": "feeds.example.org:443"}}}}
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_local_model_for_any_agent if {
	authz.allow with input as model("news", "local")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_claude_needs_a_budget if {
	not authz.allow with input as model("news", "claude-sonnet")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
	authz.allow with input as model("research", "claude-sonnet")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_kill_switch_stops_everything if {
	not authz.allow with input as connect("execution", "demo.trading212.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as on
	not authz.allow with input as model("research", "local")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as on
	authz.reason == "kill switch engaged" with input as model("research", "local")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as on
}

test_no_answer_from_the_kill_switch_counts_as_engaged if {
	every answer in [{"status_code": 0, "error": {"message": "refused"}}, {"status_code": 200, "body": {}}, {"status_code": 200, "body": {"engaged": "false"}}] {
		not authz.allow with input as model("research", "local")
			with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as answer
	}
}

test_empty_registry_allows_nothing if {
	not authz.allow with input as model("research", "local")
		with data.agents as {} with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_unknown_model_names_are_refused if {
	not authz.allow with input as model("research", "anthropic/claude-opus-5-5")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
	not authz.allow with input as model("news", "Claude-sonnet")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
	not authz.allow with input as {"attributes": model("news", "local").attributes}
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

# --- the platform's own services (B103, B104, B150) ---

service_routes := [
	{"method": "GET", "path": "/prometheus/api/v1/query", "service": "metrics"},
	{"method": "GET", "path": "/loki/api/v1/query_range", "service": "logs"},
	{"method": "GET", "path": "/platform/journal/events", "service": "journal"},
	{"method": "POST", "path": "/platform/journal/events", "service": "journal"},
	{"method": "GET", "path": "/platform/journal/events", "service": "journal-own"},
	{"method": "POST", "path": "/platform/journal/events", "service": "journal-own"},
	{"method": "POST", "path": "/platform/killswitch/engage", "service": "killswitch-engage"},
]

service(agent, method, path) := {"attributes": {
	"source": {"principal": sprintf("spiffe://platform/agent/%s", [agent])},
	"destination": {"address": {"socketAddress": {"portValue": 10002}}},
	"request": {"http": {"method": method, "host": "appliance", "path": path}},
}}

ask_service(agent, method, path, switch) if {
	authz.allow with input as service(agent, method, path)
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models
		with data.service_routes as service_routes with http.send as switch
}

test_ops_reads_metrics_and_logs_with_get_only if {
	ask_service("ops", "GET", "/prometheus/api/v1/query?query=up", off)
	ask_service("ops", "GET", "/loki/api/v1/query_range?query=x", off)
	not ask_service("ops", "POST", "/prometheus/api/v1/query", off)
	not ask_service("ops", "DELETE", "/loki/api/v1/query_range", off)
	not ask_service("ops", "GET", "/prometheus/api/v1/admin/tsdb/delete_series", off)
	not ask_service("ops", "GET", "/loki/api/v1/push", off)
}

test_ops_can_engage_the_kill_switch_and_nothing_can_disengage_it if {
	ask_service("ops", "POST", "/platform/killswitch/engage", off)
	every path in ["/platform/killswitch/disengage", "/platform/killswitch", "/platform/killswitch/engage/../disengage", "/platform/killswitch/off"] {
		not ask_service("ops", "POST", path, off)
		not ask_service("ops", "DELETE", path, off)
	}
}

test_other_agents_reach_no_service if {
	every agent in ["research", "execution", "stranger"] {
		every route in service_routes {
			not ask_service(agent, route.method, route.path, off)
		}
	}
}

test_news_reaches_the_journal_and_nothing_else if {
	every route in service_routes {
		reached := {r | some r in ["yes"]; ask_service("news", route.method, route.path, off)}
		count(reached) == count({r | some r in ["yes"]; route.path == "/platform/journal/events"})
	}
}

test_the_kill_switch_stops_the_services_too if {
	not ask_service("ops", "GET", "/prometheus/api/v1/query", on)
	not ask_service("ops", "POST", "/platform/killswitch/engage", on)
}

test_ops_has_no_way_out if {
	not authz.allow with input as connect("ops", "example.org:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

counting(agent, name, path) := object.union(model(agent, name), {"attributes": {"request": {"http": {"path": path}}}})

ask_count(agent, name, path) if {
	authz.allow with input as counting(agent, name, path)
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_tokens_are_counted_by_the_models_own_tokenizer if {
	ask_count("news", "local", "/tokenize")
	ask_count("ops", "claude-sonnet", "/utils/token_counter?call_endpoint=true")
	not ask_count("ops", "claude-sonnet", "/tokenize")
	not ask_count("ops", "local", "/utils/token_counter?call_endpoint=true")
	not ask_count("ops", "claude-sonnet", "/utils/token_counter")
	not ask_count("news", "claude-sonnet", "/utils/token_counter?call_endpoint=true")
}

# --- Trading 212 through the gateway (B163) ------------------------------------------------

gateway := {
	"live": true,
	"host": "demo.trading212.com",
	"reads": ["/api/v0/equity/positions", "/api/v0/equity/history/orders"],
	"order_path": "/api/v0/equity/orders/market",
	"order_body": `^\{"extendedHours":false,"quantity":(-?[0-9]{1,7}(?:\.[0-9]{1,10})?),"ticker":"([A-Za-z0-9_.]{1,40})"\}$`,
	"max_quantity": {"VUSAl_EQ": 2.5},
}

ask_broker(agent, method, path, body, headers, settings, switch) if {
	authz.allow with input as {"attributes": {
		"source": {"principal": sprintf("spiffe://platform/agent/%s", [agent])},
		"destination": {"address": {"socketAddress": {"portValue": 10003}}},
		"request": {"http": {"method": method, "host": "envoy", "path": path, "body": body, "headers": headers}},
	}}
		with data.agents as agents with data.broker_hosts as broker_hosts with data.broker_gateway as settings with http.send as switch
}

order(quantity, ticker) := sprintf(`{"extendedHours":false,"quantity":%s,"ticker":"%s"}`, [quantity, ticker])

sends(body) if ask_broker("execution", "POST", gateway.order_path, body, {}, gateway, off)

test_execution_may_read_the_listed_paths_only if {
	ask_broker("execution", "GET", "/api/v0/equity/positions", "", {}, gateway, off)
	ask_broker("execution", "GET", "/api/v0/equity/history/orders?limit=50", "", {}, gateway, off)
	not ask_broker("execution", "GET", "/api/v0/equity/metadata/instruments", "", {}, gateway, off)
	not ask_broker("execution", "GET", "/api/v0/equity/positions/", "", {}, gateway, off)
	not ask_broker("execution", "DELETE", "/api/v0/equity/positions", "", {}, gateway, off)
	not ask_broker("news", "GET", "/api/v0/equity/positions", "", {}, gateway, off)
	not ask_broker("rogue", "GET", "/api/v0/equity/positions", "", {}, gateway, off)
}

test_an_order_must_be_a_listed_share_within_its_limit if {
	sends(order("2.5", "VUSAl_EQ"))
	sends(order("-0.5", "VUSAl_EQ"))
	not sends(order("2.51", "VUSAl_EQ"))
	not sends(order("-2.51", "VUSAl_EQ"))
	not sends(order("0", "VUSAl_EQ"))
	not sends(order("1", "TSLA_US_EQ"))
	not ask_broker("execution", "POST", "/api/v0/equity/orders/limit", order("1", "VUSAl_EQ"), {}, gateway, off)
}

test_an_order_written_any_other_way_is_refused if {
	every body in [
		"",
		`{"extendedHours":false,"quantity":1,"quantity":999,"ticker":"VUSAl_EQ"}`,
		`{"extendedHours":true,"quantity":1,"ticker":"VUSAl_EQ"}`,
		`{"extendedHours":false,"quantity":1e6,"ticker":"VUSAl_EQ"}`,
		`{"extendedHours":false,"quantity":"1","ticker":"VUSAl_EQ"}`,
		concat("", [order("1", "VUSAl_EQ"), order("999", "VUSAl_EQ")]),
		concat("", [order("1", "VUSAl_EQ"), "\n"]),
	] {
		not sends(body)
	}
}

test_no_order_passes_when_none_is_listed if {
	none := object.union(object.remove(gateway, ["max_quantity"]), {"max_quantity": {}})
	not ask_broker("execution", "POST", gateway.order_path, order("1", "VUSAl_EQ"), {}, none, off)
}

test_a_request_cannot_ask_envoy_to_repeat_it if {
	not ask_broker("execution", "POST", gateway.order_path, order("1", "VUSAl_EQ"), {"x-envoy-retry-on": "5xx"}, gateway, off)
	not ask_broker("execution", "GET", "/api/v0/equity/positions", "", {"X-Envoy-Max-Retries": "3"}, gateway, off)
}

test_the_broker_route_obeys_its_switch_and_the_kill_switch if {
	closed := object.union(gateway, {"live": false})
	not ask_broker("execution", "GET", "/api/v0/equity/positions", "", {}, closed, off)
	not ask_broker("execution", "GET", "/api/v0/equity/positions", "", {}, gateway, on)
	not ask_broker("execution", "POST", gateway.order_path, order("1", "VUSAl_EQ"), {}, gateway, on)
}

test_nobody_tunnels_past_the_gateway if {
	tunnel := connect("execution", "demo.trading212.com:443")
	not authz.allow with input as tunnel
		with data.agents as agents with data.broker_hosts as broker_hosts with data.broker_gateway as gateway with http.send as off
	authz.allow with input as tunnel
		with data.agents as agents with data.broker_hosts as broker_hosts with data.broker_gateway as {"live": false} with http.send as off
}

# --- pages the gateway fetches (B350) ---------------------------------------------------------

readers := {"reader": {"egress": ["feeds.example.org"], "claude_budget_usd_month": 0, "broker": false, "services": [], "gateway_fetch": true}}

page(method, host, path, headers) := {"attributes": {
	"source": {"principal": "spiffe://platform/agent/reader"},
	"destination": {"address": {"socketAddress": {"portValue": 10004}}},
	"request": {"http": {"method": method, "host": host, "path": path, "headers": headers}},
}}

plain := {":authority": "feeds.example.org", ":method": "GET", ":path": "/a", "accept-encoding": "identity"}

fetched(input_) if {
	authz.allow with input as input_
		with data.agents as readers with data.broker_hosts as broker_hosts with data.models as models with http.send as off
}

test_a_listed_page_is_fetched if fetched(page("GET", "feeds.example.org", "/a?b=1", plain))

test_only_reading if not fetched(page("POST", "feeds.example.org", "/a", plain))

test_only_listed_sites if not fetched(page("GET", "evil.example.com", "/a", plain))

test_no_sign_in_goes_out if {
	not fetched(page("GET", "feeds.example.org", "/a", object.union(plain, {"authorization": "Bearer x"})))
}

test_no_long_address if {
	not fetched(page("GET", "feeds.example.org", concat("", ["/", concat("", [c | some _ in numbers.range(1, 2048); c := "a"])]), plain))
}

test_no_tunnel_for_an_agent_whose_pages_are_fetched if {
	not fetched(connect("reader", "feeds.example.org:443"))
}

# --- the fields of a model call ----------------------------------------------------------------

with_fields(agent, name, extra) := object.union(model(agent, name), {"parsed_body": object.union({"model": name}, extra)})

test_the_fields_agents_send_are_passed_on if {
	sent := {
		"messages": [], "max_tokens": 1, "temperature": 0, "seed": 0, "system": "s", "prompt": "p",
		"chat_template_kwargs": {}, "output_config": {}, "add_generation_prompt": true,
	}
	authz.allow with input as with_fields("news", "local", sent)
		with data.agents as agents with data.models as models with http.send as off
}

test_a_field_that_is_not_listed_is_refused if {
	every name in ["fallbacks", "api_base", "user_config", "stream", "anything"] {
		not authz.allow with input as with_fields("research", "local", {name: "x"})
			with data.agents as agents with data.models as models with http.send as off
	}
}
