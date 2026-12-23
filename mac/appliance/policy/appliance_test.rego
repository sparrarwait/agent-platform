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
