# Inline appliance policy (decisions B7, B49). Envoy asks this policy about every request
# an agent makes, through OPA's Envoy ext_authz plugin. Default deny.
#
# data.agents     generated from config/agents.yaml by agent_platform.appliance.render
# data.models     {name: {"claude": bool}}, generated from LiteLLM's model list
# data.service_routes  the platform services' exact routes (B150), generated from
#                 agent_platform.appliance.render.SERVICE_ROUTES
#
# The kill switch isn't data: it is asked for on every request (B151), and no answer counts
# as engaged.
package appliance.authz

import rego.v1

default allow := false

prefix := "spiffe://platform/agent/"

# The client certificate's SPIFFE ID, which Envoy has already checked against the
# intermediate CA during mutual TLS.
principal := input.attributes.source.principal

agent_name := trim_prefix(principal, prefix) if startswith(principal, prefix)

agent := data.agents[agent_name]

port := input.attributes.destination.address.socketAddress.portValue

request := input.attributes.request.http

# Fail closed: unless the kill switch says explicitly that it is off, it is on. The reader
# (mac/appliance/killswitch/serve.py) opens the file each time, so there is nothing to go
# stale; a refused connection, a timeout or a strange answer all leave this undefined.
engaged if not killswitch_off

killswitch_off if killswitch.body.engaged == false

killswitch := http.send({
	"method": "GET",
	"url": "http://killswitch:8090/",
	"timeout": "250ms",
	"raise_error": false,
	"force_cache": false,
})

# Model calls on the model listener (10001): only model names LiteLLM routes
# (data.models, generated from the same list), local models for any registered agent, and
# Claude models only for an agent with a Claude budget. An unknown name is refused.
model_paths := {"/v1/chat/completions", "/v1/completions", "/v1/embeddings"}

requested_model := input.parsed_body.model

allow if {
	not engaged
	agent
	port == 10001
	request.method == "POST"
	request.path in model_paths
	model_allowed
}

model_allowed if {
	data.models[requested_model].claude == false
}

model_allowed if {
	data.models[requested_model].claude == true
	agent.claude_budget_usd_month > 0
}

# Counting tokens before a call (B113), with the model's own tokenizer: the local model's
# server, or Anthropic's counting endpoint through LiteLLM. The same models as above.
count_paths := {"/tokenize": "local", "/utils/token_counter?call_endpoint=true": "claude"}

allow if {
	not engaged
	agent
	port == 10001
	request.method == "POST"
	kind := count_paths[request.path]
	data.models[requested_model].claude == (kind == "claude")
	model_allowed
}

# The platform's own services on the service listener (10002, B150): exact method and path,
# and only the services in the agent's registry entry.
allow if {
	not engaged
	agent
	port == 10002
	some route in data.service_routes
	route.method == request.method
	route.path == split(request.path, "?")[0]
	route.service in agent.services
}

# Outbound tunnels on the egress listener (10000): CONNECT to port 443 of an exact host on
# the agent's allow-list. Broker hosts additionally need broker access.
connect_host := split(request.host, ":")[0] if {
	request.method == "CONNECT"
	endswith(request.host, ":443")
}

allow if {
	not engaged
	agent
	port == 10000
	connect_host in agent.egress
	not broker_violation
}

broker_violation if {
	connect_host in data.broker_hosts
	not agent.broker
}

# A reason for the decision log, so refusals are explainable in Grafana.
reason := "kill switch engaged" if {
	engaged
} else := "unknown agent" if {
	not agent
} else := "allowed" if {
	allow
} else := "not on this agent's allow-list"
