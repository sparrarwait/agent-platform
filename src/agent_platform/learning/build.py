"""Build the learning area: one page, from learn/ and the platform's real settings (B180).

    python -m agent_platform.learning.build --out learning.html

The words are written by hand in learn/. Everything that could go out of date comes from the
settings instead: which agents exist and what each may do, the spending limit, how long a pass
lasts, and whether each decision is running yet. The page is a single file with no server and no
network requests. It shows no live data, and links to Grafana for that.
"""

from __future__ import annotations

import argparse
import inspect
import json
import re
from pathlib import Path
from typing import Any

import yaml

from agent_platform.appliance import render
from agent_platform.compliance import DECISIONS, ENFORCEMENT, ROOT
from agent_platform.identity import registry as registry_mod
from agent_platform.identity.registry import Registry
from agent_platform.learning import gateway

LEARN = ROOT / "learn"
FIELD = re.compile(r"\{([a-z_]+)\}")
STATES = {"planned": "Agreed, not built", "built": "Built, not running yet", "deployed": "Running"}
SERVICES = {
    "metrics": "read measurements", "logs": "read logs", "alerts": "read alerts",
    "journal": "read and write the journal", "journal-own": "write the journal and read its own entries",
    "notes": "send you notes", "killswitch-engage": "turn the kill switch on",
}


def facts(registry: Registry) -> dict[str, str]:
    """What {name} in the text turns into."""
    cap = inspect.signature(render.litellm_config).parameters["monthly_cap_usd"].default
    return {
        "cap": f"{cap:g}",
        "minutes": str(registry.certificate_lifetime_minutes),
        "news_sites": str(len(registry.agents["news"].egress)),
        "broker_gateway": "on" if registry.broker_gateway.live else "off",
    }


def fill(node: Any, values: dict[str, str]) -> Any:
    if isinstance(node, str):
        return FIELD.sub(lambda m: values[m[1]], node)  # an unknown name is a KeyError, on purpose
    if isinstance(node, list):
        return [fill(item, values) for item in node]
    if isinstance(node, dict):
        return {key: fill(value, values) for key, value in node.items()}
    return node


def decision_states() -> dict[str, str]:
    """Each live decision's state, in words. A superseded or missing one isn't here."""
    live = set()
    for line in DECISIONS.read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if re.fullmatch(r"B\d+", cells[0]) and cells[4] == "Agreed":
            live.add(cells[0])
    states = yaml.safe_load(ENFORCEMENT.read_text())
    return {d: STATES[states[d]["state"]] for d in live}


def policies(registry: Registry) -> list[dict[str, Any]]:
    """What each agent that is on may do, as the gateway sees it."""
    return [{
        "name": a.name,
        "sites": list(a.egress),
        "claude": a.claude_budget_usd_month > 0,
        "services": [SERVICES[s] for s in a.services],
    } for a in registry.agents.values() if a.live]


def content(registry: Registry | None = None) -> dict[str, Any]:
    registry = registry or registry_mod.load()
    values = facts(registry)
    pages = {p.stem: fill(yaml.safe_load(p.read_text()), values) for p in sorted((LEARN / "components").glob("*.yaml"))}
    return {
        "map": fill(yaml.safe_load((LEARN / "map.yaml").read_text()), values),
        "pages": pages,
        "states": decision_states(),
        "policies": policies(registry),
        "off": [a.name for a in registry.agents.values() if not a.live],
        "simulator": gateway.simulator(registry),
    }


def page(data: dict[str, Any]) -> str:
    template = (LEARN / "page.html").read_text()
    # "<" is escaped so that no text can close the script element it sits in.
    return template.replace("__CONTENT__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.write_text(page(content()))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
