# Inline appliance policy (decisions B7, B49). Envoy asks this policy about every request
# an agent makes, through OPA's Envoy ext_authz plugin. Default deny.
#
# data.agents     generated from config/agents.yaml by agent_platform.appliance.render
# data.models     {name: {"claude": bool}}, generated from LiteLLM's model list
# data.service_routes  the platform services' exact routes (B150), generated from
#                 agent_platform.appliance.render.SERVICE_ROUTES
# data.broker_gateway  the gateway's own route to Trading 212 demo (B163): whether it is live,
#                 its exact paths, how an order is written, and the most one may trade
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

# A model call carries only the fields the platform's agents send. LiteLLM reads many more, and
# some change which model answers, so anything not listed here is refused.
model_fields := {
	"model", "messages", "prompt", "system", "max_tokens", "temperature", "seed",
	"chat_template_kwargs", "output_config", "add_generation_prompt",
}

listed_fields_only if count({name | some name, _ in input.parsed_body} - model_fields) == 0

allow if {
	not engaged
	agent
	port == 10001
	request.method == "POST"
	request.path in model_paths
	model_allowed
	listed_fields_only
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
	listed_fields_only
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
# the agent's allow-list. Broker hosts additionally need broker access. A mail server is
# reached on its sending port (data.mail_ports, B346) and no other.
connect_host := host if {
	request.method == "CONNECT"
	[host, port_text] := split(request.host, ":")
	port_text == format_int(sending_port(host), 10)
}

sending_port(host) := data.mail_ports[host]

sending_port(host) := 443 if not data.mail_ports[host]

allow if {
	not engaged
	agent
	port == 10000
	connect_host in agent.egress
	not broker_violation
	not agent.gateway_fetch
}

broker_violation if {
	connect_host in data.broker_hosts
	not agent.broker
}

# Once the gateway makes the calls itself, nobody may tunnel past it.
broker_violation if {
	connect_host in data.broker_hosts
	data.broker_gateway.live
}

# Pages the gateway fetches (10004, B350): a GET for a site on the agent's list, with no body and
# no header that could carry anything, such as a sign-in. Envoy sets the few headers sites need.
fetch_headers := {
	":authority", ":method", ":path", ":scheme", "host", "user-agent", "accept-encoding",
	"x-forwarded-proto", "x-request-id",
}

longest_address := 2048

allow if {
	not engaged
	agent.gateway_fetch
	port == 10004
	request.method == "GET"
	request.host in agent.egress
	not request.host in data.broker_hosts
	count(request.path) <= longest_address
	not other_headers
}

other_headers if {
	some name, _ in request.headers
	not name in fetch_headers
}

# Trading 212 through the gateway (10003, B163), which reads each request and adds the key.
broker_caller if {
	not engaged
	agent.broker
	port == 10003
	data.broker_gateway.live
	data.broker_gateway.host in agent.egress
	not asks_for_a_retry
}

# Envoy can be told to resend by the request's own headers, and an order must go once (C1).
# Envoy already drops these headers when an agent sends them; this holds if that ever changes.
asks_for_a_retry if {
	some name, _ in request.headers
	regex.match(`^x-envoy-(retry|max-retries|hedge)`, lower(name))
}

allow if {
	broker_caller
	request.method == "GET"
	split(request.path, "?")[0] in data.broker_gateway.reads
}

allow if {
	broker_caller
	request.method == "POST"
	request.path == data.broker_gateway.order_path
	order_within_limits
}

# [whole body, quantity, ticker]. A sell has a negative quantity. Trading 212's market order has
# no price, so a limit in pounds belongs to the check before the order (X4), not here.
order := regex.find_all_string_submatch_n(data.broker_gateway.order_body, request.body, 1)[0]

order_within_limits if {
	quantity := abs(to_number(order[1]))
	quantity > 0
	quantity <= data.broker_gateway.max_quantity[order[2]]
}

# A reason for the decision log, so refusals are explainable in Grafana.
reason := "kill switch engaged" if {
	engaged
} else := "unknown agent" if {
	not agent
} else := "allowed" if {
	allow
} else := "a field the gateway doesn't pass on" if {
	port == 10001
	not listed_fields_only
} else := "not an order the gateway may pass on" if {
	port == 10003
	request.method == "POST"
} else := "not on this agent's allow-list"
