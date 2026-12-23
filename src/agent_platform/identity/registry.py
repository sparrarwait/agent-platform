"""The agent registry in config/agents.yaml, validated strictly (fail closed)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "agents.yaml"
# The platform services an agent may be allowed to use (B150). The routes behind each one are
# in agent_platform.appliance.render.SERVICE_ROUTES.
SERVICES = frozenset({"metrics", "logs", "alerts", "journal", "notes", "killswitch-engage"})
BROKER_HOSTS = {"demo.trading212.com", "live.trading212.com"}


class RegistryError(ValueError):
    pass


@dataclass(frozen=True)
class Agent:
    name: str
    description: str
    egress: tuple[str, ...]
    claude_budget_usd_month: float
    broker: bool
    services: tuple[str, ...] = ()
    live: bool = False

    def spiffe_id(self, trust_domain: str) -> str:
        return f"spiffe://{trust_domain}/agent/{self.name}"


@dataclass(frozen=True)
class Registry:
    trust_domain: str
    certificate_lifetime_minutes: int
    agents: dict[str, Agent]

    def get(self, name: str) -> Agent | None:
        """An agent that is switched on (B165). `agents` holds every agent, on or off."""
        agent = self.agents.get(name)
        return agent if agent and agent.live else None

    def by_spiffe_id(self, spiffe_id: str) -> Agent | None:
        prefix = f"spiffe://{self.trust_domain}/agent/"
        if not spiffe_id.startswith(prefix):
            return None
        return self.get(spiffe_id[len(prefix):])


def load(path: Path = DEFAULT_PATH) -> Registry:
    """Load the YAML registry, or the JSON copy Ansible deploys on the Mac (stdlib only there)."""
    if path.suffix == ".json":
        import json  # noqa: PLC0415

        return parse(json.loads(path.read_text()))
    import yaml  # noqa: PLC0415 - only the repo's YAML original needs PyYAML

    return parse(yaml.safe_load(path.read_text()))


def parse(data: object) -> Registry:
    if not isinstance(data, dict) or set(data) != {"trust_domain", "certificate_lifetime_minutes", "agents"}:
        raise RegistryError("expected exactly trust_domain, certificate_lifetime_minutes, agents")
    domain = data["trust_domain"]
    if not isinstance(domain, str) or not NAME.match(domain):
        raise RegistryError("trust_domain must be a short lower-case name")
    lifetime = data["certificate_lifetime_minutes"]
    if not isinstance(lifetime, int) or isinstance(lifetime, bool) or not 5 <= lifetime <= 60:
        raise RegistryError("certificate_lifetime_minutes must be 5 to 60 (B6: at most one hour)")
    if not isinstance(data["agents"], list) or not data["agents"]:
        raise RegistryError("agents must be a non-empty list")

    agents: dict[str, Agent] = {}
    for entry in data["agents"]:
        if not isinstance(entry, dict) or set(entry) != {
            "name", "description", "egress", "claude_budget_usd_month", "broker", "services", "live"
        }:
            raise RegistryError(f"agent entry has wrong keys: {entry!r}")
        name = entry["name"]
        if not isinstance(name, str) or not NAME.match(name):
            raise RegistryError(f"bad agent name {name!r}")
        if name in agents:
            raise RegistryError(f"duplicate agent {name!r}")
        egress = entry["egress"]
        if not isinstance(egress, list) or not all(isinstance(h, str) and HOST.match(h) for h in egress):
            raise RegistryError(f"{name}: egress must be a list of exact hostnames (no wildcards)")
        broker = entry["broker"]
        if not isinstance(broker, bool):
            raise RegistryError(f"{name}: broker must be true or false")
        if not broker and BROKER_HOSTS & set(egress):
            raise RegistryError(f"{name}: only an agent with broker: true may reach Trading 212")
        live = entry["live"]
        if not isinstance(live, bool):
            raise RegistryError(f"{name}: live must be true or false")
        budget = entry["claude_budget_usd_month"]
        if not isinstance(budget, int | float) or isinstance(budget, bool) or not 0 <= budget <= 5:
            raise RegistryError(f"{name}: claude_budget_usd_month must be 0 to 5")
        services = entry["services"]
        if not isinstance(services, list) or not all(isinstance(s, str) and s in SERVICES for s in services):
            raise RegistryError(f"{name}: services must be a list from {sorted(SERVICES)}")
        agents[name] = Agent(name, str(entry["description"]), tuple(egress), float(budget), broker, tuple(services), live)

    brokers = [a.name for a in agents.values() if a.broker]
    if len(brokers) > 1:
        raise RegistryError(f"only one agent may have broker access, found {brokers}")
    return Registry(domain, lifetime, agents)
