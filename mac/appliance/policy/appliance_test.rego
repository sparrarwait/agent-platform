package appliance.authz_test

import rego.v1

import data.appliance.authz

agents := {
	"news": {"egress": ["feeds.example.org"], "claude_budget_usd_month": 0, "broker": false},
	"research": {"egress": [], "claude_budget_usd_month": 2, "broker": false},
	"execution": {"egress": ["demo.trading212.com"], "claude_budget_usd_month": 0, "broker": true},
	"rogue": {"egress": ["demo.trading212.com"], "claude_budget_usd_month": 0, "broker": false},
}

broker_hosts := ["demo.trading212.com", "live.trading212.com"]

models := {"local": {"claude": false}, "claude-sonnet": {"claude": true}}

off := {"engaged": false}

on := {"engaged": true}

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
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_agent_cannot_reach_other_hosts if {
	not authz.allow with input as connect("news", "evil.example.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_only_port_443 if {
	not authz.allow with input as connect("news", "feeds.example.org:22")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_execution_reaches_the_broker if {
	authz.allow with input as connect("execution", "demo.trading212.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_research_never_reaches_the_broker if {
	not authz.allow with input as connect("research", "demo.trading212.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_broker_host_needs_broker_access_even_if_listed if {
	not authz.allow with input as connect("rogue", "demo.trading212.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_unknown_agent_is_refused if {
	not authz.allow with input as connect("intruder", "feeds.example.org:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_missing_principal_is_refused if {
	not authz.allow with input as {"attributes": {"request": {"http": {"method": "CONNECT", "host": "feeds.example.org:443"}}}}
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_local_model_for_any_agent if {
	authz.allow with input as model("news", "local")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_claude_needs_a_budget if {
	not authz.allow with input as model("news", "claude-sonnet")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
	authz.allow with input as model("research", "claude-sonnet")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_kill_switch_stops_everything if {
	not authz.allow with input as connect("execution", "demo.trading212.com:443")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as on
	not authz.allow with input as model("research", "local")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as on
	authz.reason == "kill switch engaged" with input as model("research", "local")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as on
}

test_missing_kill_switch_data_counts_as_engaged if {
	not authz.allow with input as model("research", "local")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models
}

test_empty_registry_allows_nothing if {
	not authz.allow with input as model("research", "local")
		with data.agents as {} with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}

test_unknown_model_names_are_refused if {
	not authz.allow with input as model("research", "anthropic/claude-opus-5-5")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
	not authz.allow with input as model("news", "Claude-sonnet")
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
	not authz.allow with input as {"attributes": model("news", "local").attributes}
		with data.agents as agents with data.broker_hosts as broker_hosts with data.models as models with data.killswitch as off
}
