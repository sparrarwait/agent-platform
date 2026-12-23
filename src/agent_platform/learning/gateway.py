"""What the gateway would answer, for the learning area's "try it" (decision B180).

This is a plain copy of the rules in mac/appliance/policy/appliance.rego, for a page that has no
OPA to ask. It decides nothing on the platform. tests/test_learning.py puts every combination to
the real policy and fails if one answer differs, so the page can't teach a rule that isn't true.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_platform.appliance import render
from agent_platform.identity.registry import BROKER_HOSTS, Registry

GATES = ("The pass", "The kill switch", "The rules", "On its way")
STRANGER = "stranger"


@dataclass(frozen=True)
class Request:
    id: str
    label: str
    port: int
    method: str
    target: str  # the site for a tunnel, otherwise the path
    model: str = ""
    onward: str = ""  # what happens after a yes


REQUESTS = (
    Request("local", "Ask the local model a question", render.MODEL_PORT, "POST", "/v1/chat/completions", "local",
            "LiteLLM hands the question to the model on the Mac. It costs nothing."),
    Request("claude", "Ask Claude a question", render.MODEL_PORT, "POST", "/v1/chat/completions", "claude-sonnet",
            "LiteLLM adds the paid key, sends the question and counts the cost."),
    Request("listed", "Read the LangChain blog", render.EGRESS_PORT, "CONNECT", "www.langchain.com", "",
            "Envoy opens a sealed connection to that one site."),
    Request("unlisted", "Send something to a site nobody listed", render.EGRESS_PORT, "CONNECT", "example.com", "",
            "Envoy opens a sealed connection to that one site."),
    Request("broker", "Connect to Trading 212's practice account", render.EGRESS_PORT, "CONNECT", render.BROKER_HOST, "",
            "Envoy opens a sealed connection through the watchman, so the broker sees our fixed address."),
    Request("metrics", "Look at the platform's measurements", render.SERVICE_PORT, "GET", "/prometheus/api/v1/query", "",
            "Envoy passes the question to Monitoring."),
    Request("note", "Send you a Telegram note", render.SERVICE_PORT, "POST", "/platform/notes", "",
            "Envoy passes it to the front desk, which checks the agent's signature again."),
    Request("stop", "Turn the kill switch on", render.SERVICE_PORT, "POST", "/platform/killswitch/engage", "",
            "Envoy passes it to the front desk, which turns the switch on. Everything after this is refused."),
    Request("restart", "Turn the kill switch off", render.SERVICE_PORT, "POST", "/platform/killswitch/disengage"),
)

# id -> (label, what the kill switch reader answers; None when the rule keeper itself is silent)
CONDITIONS: dict[str, tuple[str, Any]] = {
    "normal": ("Everything is working", {"status_code": 200, "body": {"engaged": False}}),
    "switch-on": ("The kill switch is on", {"status_code": 200, "body": {"engaged": True}}),
    "switch-lost": ("The kill switch can't be read", {"status_code": 0, "error": {"message": "refused"}}),
    "no-rules": ("The rule keeper has stopped", None),
}


def callers(registry: Registry) -> list[dict[str, str]]:
    """Every agent that is on, one that is off, and someone with no pass."""
    shown = [{"id": a.name, "label": f"The {a.name} agent"} for a in registry.agents.values() if a.live]
    off = next((a.name for a in registry.agents.values() if not a.live), None)
    if off:
        shown.append({"id": off, "label": f"The {off} agent, which is switched off"})
    return [*shown, {"id": STRANGER, "label": "A program with no pass"}]


def permitted(registry: Registry, name: str, request: Request) -> tuple[bool, str]:
    """The rule keeper's own answer once the pass is good and the kill switch is off, and why."""
    data = render.opa_data(registry)
    agent = data["agents"].get(name)
    if agent is None:
        return False, "The rule keeper doesn't know this name."
    if request.port == render.MODEL_PORT:
        if not data["models"][request.model]["claude"]:
            return True, "Any agent that is switched on may use the local model."
        if agent["claude_budget_usd_month"] > 0:
            return True, f"{name} has money set aside for Claude."
        return False, f"{name} has no money set aside for Claude."
    if request.port == render.EGRESS_PORT:
        if request.target in BROKER_HOSTS:
            if data["broker_gateway"]["live"]:
                return False, "Nobody may go round the gateway's own broker entrance."
            if not agent["broker"]:
                return False, f"Only one agent may reach the broker, and it isn't {name}."
        if request.target in agent["egress"]:
            return True, f"{request.target} is on {name}'s list of sites."
        return False, f"{request.target} isn't on {name}'s list of sites."
    services = {r["service"] for r in data["service_routes"]
                if (r["method"], r["path"]) == (request.method, request.target)}
    if not services:
        return False, "No rule allows this for any agent. Only a person at the Mac can do it."
    if services & set(agent["services"]):
        return True, f"This is one of the things {name} may ask for."
    return False, f"This isn't one of the things {name} may ask for."


def answer(registry: Registry, name: str, request: Request, condition: str) -> dict[str, Any]:
    """Which gate stopped it (3 means none did), and one sentence for each gate reached."""
    entry = registry.agents.get(name)
    if entry is None:
        return {"gate": 0, "why": ["It has no certificate, so Envoy ends the conversation before it starts."]}
    if not entry.live:
        return {"gate": 0, "why": [f"{name} is switched off, so it is given no pass."]}
    why = [f"Envoy checks the certificate. It really is {name}, and the pass is in date."]
    _, switch = CONDITIONS[condition]
    if switch is None:
        return {"gate": 1, "why": [*why, "Envoy asks the rule keeper and hears nothing within half a second. No answer means no."]}
    if switch.get("body", {}).get("engaged") is not False:
        return {"gate": 1, "why": [*why, "The switch is on, so every agent is refused, whatever it asks." if "body" in switch
                                   else "The switch can't be read, so it counts as on."]}
    why.append("The switch is off, so the rule keeper goes on to the rules.")
    allowed, reason = permitted(registry, name, request)
    why.append(reason)
    return {"gate": 3, "why": [*why, request.onward]} if allowed else {"gate": 2, "why": why}


def simulator(registry: Registry) -> dict[str, Any]:
    who = callers(registry)
    return {
        "gates": list(GATES),
        "callers": who,
        "requests": [{"id": r.id, "label": r.label} for r in REQUESTS],
        "conditions": [{"id": c, "label": label} for c, (label, _) in CONDITIONS.items()],
        "answers": {
            f"{c['id']}|{r.id}|{condition}": answer(registry, c["id"], r, condition)
            for c in who for r in REQUESTS for condition in CONDITIONS
        },
    }
