"""The agent registry in config/agents.yaml, validated strictly (fail closed)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path


NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "agents.yaml"
# The platform services an agent may be allowed to use (B150). The routes behind each one are
# in agent_platform.appliance.render.SERVICE_ROUTES.
SERVICES = frozenset({"metrics", "logs", "alerts", "journal", "journal-own", "notes", "killswitch-engage"})
# The agent register's columns (B175). They describe an agent and grant it nothing.
AREAS = ("reporting", "investment", "platform", "personal-data", "shopping")
LEVELS = {0: "analyse", 1: "advise", 2: "act on approval", 3: "act within caps", 4: "break on purpose"}
BROKER_HOSTS = {"demo.trading212.com", "live.trading212.com"}
# Mail servers, reached on their sending port and no other (B346). Only an agent that acts on the
# owner's approval may list one, so none can send by itself.
MAIL_PORTS = {"smtp.gmail.com": 465}
# The agents that have an approval step, so may be level 2: mailgate sends only what was approved on
# the mail page (B347).
APPROVAL_STEPS = frozenset({"mailgate"})
TICKER = re.compile(r"^[A-Za-z0-9_.]{1,40}$")  # Trading 212's own names, such as VUSAl_EQ
MAX_ORDERS_PER_DAY = 20  # the most the registry may ask for; a daily system needs far fewer


class RegistryError(ValueError):
    pass


@dataclass(frozen=True)
class Agent:
    name: str
    description: str
    egress: tuple[str, ...]
    claude_budget_usd_month: float
    broker: bool
    services: tuple[str, ...]
    live: bool
    area: str
    permission_level: int
    gateway_fetch: bool = False  # the gateway fetches its pages, and it opens no tunnel (B350)

    def spiffe_id(self, trust_domain: str) -> str:
        return f"spiffe://{trust_domain}/agent/{self.name}"


@dataclass(frozen=True)
class Planned:
    """An idea for an agent. It is not an Agent, so nothing can give it a certificate or access."""

    name: str
    description: str
    area: str
    permission_level: int


@dataclass(frozen=True)
class BrokerGateway:
    """The gateway's own route to Trading 212 demo, and the orders it lets through (B163)."""

    live: bool = False
    max_orders_per_day: int = 0
    # Ticker -> the largest quantity one order may buy or sell. Empty: no orders at all.
    max_quantity: dict[str, Decimal] = field(default_factory=dict)

    @property
    def orders_on(self) -> bool:
        """The one switch for practice orders (B193)."""
        return self.live and self.max_orders_per_day > 0 and bool(self.max_quantity)


@dataclass(frozen=True)
class Registry:
    trust_domain: str
    certificate_lifetime_minutes: int
    agents: dict[str, Agent]
    planned: tuple[Planned, ...] = ()
    broker_gateway: BrokerGateway = BrokerGateway()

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


def _describe(entry: dict, seen: set[str]) -> tuple[str, str, int]:
    """The name, area and level that agents and ideas share, checked."""
    name, area, level = entry["name"], entry["area"], entry["permission_level"]
    if not isinstance(name, str) or not NAME.match(name):
        raise RegistryError(f"bad agent name {name!r}")
    if name in seen:
        raise RegistryError(f"duplicate agent {name!r}")
    if area not in AREAS:
        raise RegistryError(f"{name}: area must be one of {list(AREAS)}")
    if not isinstance(level, int) or isinstance(level, bool) or level not in LEVELS:
        raise RegistryError(f"{name}: permission_level must be 0 to 4")
    seen.add(name)
    return name, area, level


def _broker_gateway(entry: object) -> BrokerGateway:
    if not isinstance(entry, dict) or set(entry) != {"live", "max_orders_per_day", "max_quantity"}:
        raise RegistryError("broker_gateway needs exactly live, max_orders_per_day and max_quantity")
    live, daily, limits = entry["live"], entry["max_orders_per_day"], entry["max_quantity"]
    if not isinstance(live, bool):
        raise RegistryError("broker_gateway: live must be true or false")
    if not isinstance(daily, int) or isinstance(daily, bool) or not 0 <= daily <= MAX_ORDERS_PER_DAY:
        raise RegistryError(f"broker_gateway: max_orders_per_day must be 0 to {MAX_ORDERS_PER_DAY}")
    if not isinstance(limits, dict):
        raise RegistryError("broker_gateway: max_quantity must map tickers to quantities")
    checked = {}
    for ticker, quantity in limits.items():
        if not isinstance(ticker, str) or not TICKER.match(ticker):
            raise RegistryError(f"broker_gateway: bad ticker {ticker!r}")
        if not isinstance(quantity, int | float) or isinstance(quantity, bool) or not 0 < quantity <= 1_000_000:
            raise RegistryError(f"broker_gateway: {ticker} needs a quantity above 0 and at most 1,000,000")
        checked[ticker] = Decimal(str(quantity))
    if bool(checked) != bool(daily):
        raise RegistryError("broker_gateway: orders need both max_quantity and max_orders_per_day, or neither")
    return BrokerGateway(live, daily, checked)


def parse(data: object) -> Registry:
    if not isinstance(data, dict) or set(data) != {
        "trust_domain", "certificate_lifetime_minutes", "agents", "planned", "broker_gateway", "gateway_fetch"
    }:
        raise RegistryError("expected exactly trust_domain, certificate_lifetime_minutes, agents, "
                            "planned, broker_gateway, gateway_fetch")
    domain = data["trust_domain"]
    if not isinstance(domain, str) or not NAME.match(domain):
        raise RegistryError("trust_domain must be a short lower-case name")
    lifetime = data["certificate_lifetime_minutes"]
    if not isinstance(lifetime, int) or isinstance(lifetime, bool) or not 5 <= lifetime <= 60:
        raise RegistryError("certificate_lifetime_minutes must be 5 to 60 (B6: at most one hour)")
    if not isinstance(data["agents"], list) or not data["agents"]:
        raise RegistryError("agents must be a non-empty list")

    agents: dict[str, Agent] = {}
    seen: set[str] = set()
    for entry in data["agents"]:
        if not isinstance(entry, dict) or set(entry) != {
            "name", "description", "egress", "claude_budget_usd_month", "broker", "services", "live",
            "area", "permission_level",
        }:
            raise RegistryError(f"agent entry has wrong keys: {entry!r}")
        name, area, level = _describe(entry, seen)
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
        agents[name] = Agent(name, str(entry["description"]), tuple(egress), float(budget), broker,
                             tuple(services), live, area, level)

    fetched = data["gateway_fetch"]
    if not isinstance(fetched, list) or not all(n in agents and not agents[n].broker for n in fetched):
        raise RegistryError("gateway_fetch must list agents from the registry, never the broker's")
    for name in fetched:
        agents[name] = replace(agents[name], gateway_fetch=True)
    brokers = [a.name for a in agents.values() if a.broker]
    if len(brokers) > 1:
        raise RegistryError(f"only one agent may have broker access, found {brokers}")
    # What a level says must be what the access allows (B175). Trading is the only way to act alone, and
    # level 2 is only for an agent whose every action waits for Chris's yes (B347).
    # Level 4 attacks our own locks, so it is given nothing it could misuse if one gives way (B185).
    for a in agents.values():
        if a.broker != (a.permission_level == 3):
            raise RegistryError(f"{a.name}: broker access and permission_level 3 go together")
        if a.permission_level == 2 and a.name not in APPROVAL_STEPS:
            raise RegistryError(f"{a.name}: permission_level 2 needs an approval step, which it doesn't have")
        if a.permission_level != 2 and set(MAIL_PORTS) & set(a.egress):
            raise RegistryError(f"{a.name}: only an agent that acts on approval may reach a mail server (B346)")
        if a.permission_level == 4 and (a.egress or a.claude_budget_usd_month or a.services != ("journal-own",)):
            raise RegistryError(f"{a.name}: permission_level 4 may only write the journal, as itself (B185)")

    if not isinstance(data["planned"], list):
        raise RegistryError("planned must be a list")
    planned = []
    for entry in data["planned"]:
        if not isinstance(entry, dict) or set(entry) != {"name", "description", "area", "permission_level"}:
            raise RegistryError(f"a planned agent has only a name, description, area and level: {entry!r}")
        name, area, level = _describe(entry, seen)
        planned.append(Planned(name, str(entry["description"]), area, level))
    return Registry(domain, lifetime, agents, tuple(planned), _broker_gateway(data["broker_gateway"]))
