"""Build the preview of what ServiceNow would hold (decision B360).

Nothing here talks to ServiceNow or to anything else. It writes CSV files that a person reads and
then imports by hand. Every word in them comes from config/servicenow.yaml; the rest of the
repository is read only to check that nothing has been left out.

    python -m agent_platform.servicenow

The files go in `servicenow-preview/` under the folder it is run from. It takes no path, so nothing
that runs it can choose where it writes.
"""

from __future__ import annotations

import copy
import csv
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "servicenow.yaml"

# The only columns that can leave. `correlation_id` is ServiceNow's own field for the sender's id,
# so a second import updates a record in place of making another.
RECORD = ("table", "name", "short_description", "correlation_id")
LINK = ("parent", "relationship", "child")
ID = "agent-platform:"
LINK_FILES = ("relationships", "asset_links")
OUT = "servicenow-preview"


def _yaml(path: str | Path) -> dict:
    return yaml.safe_load((ROOT / path).read_text())


def _record(table: str, key: str, entry: dict) -> dict:
    return {
        "table": table,
        "name": entry["name"],
        "short_description": entry["description"],
        "correlation_id": ID + key,
    }


def missing(config: dict) -> list[str]:
    """What the repository has that the approved file doesn't name, or the other way round."""
    register = _yaml("config/agents.yaml")["agents"]
    models = _yaml("config/models.yaml")["models"]
    parts = _yaml("learn/map.yaml")["parts"]
    domains = [_yaml(p) for p in sorted((ROOT / "config" / "domains").glob("*.yaml"))]
    containers = {
        c
        for p in parts
        if p["id"] != "agents"
        for c in p.get("covers", {}).get("containers", [])
    }
    wanted = {
        "capabilities": {d["id"] for d in domains},
        "agents": {a["name"] for a in register if a["live"]},
        "models": {m["id"] for m in models if m["status"] == "in use"},
    }
    problems = []
    for section, ids in wanted.items():
        problems += [
            f"{section}: {i} has no entry" for i in sorted(ids - set(config[section]))
        ]
        problems += [
            f"{section}: {i} is not in use" for i in sorted(set(config[section]) - ids)
        ]
    problems += [
        f"components: {c} has no entry"
        for c in sorted(containers - set(config["components"]))
    ]
    homes = {part for d in domains for part in d["owns"].get("parts", [])}
    for key, entry in config["components"].items():
        if entry["part"] not in homes:
            problems.append(
                f"components: {key} is on part {entry['part']}, which no domain owns"
            )
        if entry["host"] not in config["infrastructure"]:
            problems.append(f"components: {key} runs on an unknown host")
    return problems


def unfit(config: dict) -> list[str]:
    """Words in the outgoing text that must never reach the instance."""
    problems = []
    for row in (
        r
        for name, rows in build(config).items()
        if name not in LINK_FILES
        for r in rows
    ):
        text = f"{row['name']} {row['short_description']}".lower()
        problems += [
            f"{row['correlation_id']}: says '{w}'" for w in config["never"] if w in text
        ]
        if re.search(r"[0-9£$€@]|https?:|\.(com|org|net)\b", row["short_description"]):
            problems.append(f"{row['correlation_id']}: has a figure or an address")
    return problems


def _in_area(config: dict, entry: dict, home: dict) -> dict:
    """The area goes in the words: there is no plain CMDB link from a capability to a CI."""
    area = config["capabilities"][home[entry["part"]]]["name"]
    return {**entry, "description": f"{entry['description']} Part of the {area} area."}


def _marked(config: dict) -> dict:
    """Every name carries the platform's mark. A shared instance may already have a Grafana or a
    Security record, and an import matched by name must not land on it."""
    mark = config["mark"]
    out = copy.deepcopy(config)
    out["platform"]["name"] = f"{mark} {out['platform']['name']}"
    out["platform"]["service_instance"] = (
        f"{mark} {out['platform']['service_instance']}"
    )
    for section in ("capabilities", "components", "infrastructure", "agents", "models"):
        for entry in out[section].values():
            entry["name"] = f"{mark} {entry['name']}"
    return out


def build(config: dict) -> dict[str, list[dict]]:
    """The preview, one list of rows for each file."""
    config = _marked(config)
    domains = [_yaml(p) for p in sorted((ROOT / "config" / "domains").glob("*.yaml"))]
    home = {part: d["id"] for d in domains for part in d["owns"].get("parts", [])}
    platform = config["platform"]
    app = {"name": platform["name"], "description": platform["description"]}
    service = {
        "name": platform["service_instance"],
        "description": platform["description"],
    }
    out: dict[str, list[dict]] = {
        "business_application": [_record("cmdb_ci_business_app", platform["id"], app)],
        "business_capabilities": [
            _record("cmdb_ci_business_capability", f"capability:{k}", v)
            for k, v in config["capabilities"].items()
        ],
        "service_instance": [_record("cmdb_ci_service_auto", "service", service)],
        "infrastructure": [
            _record(v["table"], f"host:{k}", v)
            for k, v in config["infrastructure"].items()
        ],
        "application_cis": [
            _record("cmdb_ci_appl", f"component:{k}", _in_area(config, v, home))
            for k, v in config["components"].items()
        ],
        "ai_application_cis": [
            _record("cmdb_ci_appl_ai_application", f"agent-ci:{k}", v)
            for k, v in config["agents"].items()
        ],
        "ai_system_assets": [
            _record("alm_ai_system_digital_asset", f"agent:{k}", v)
            for k, v in config["agents"].items()
        ],
        "ai_model_assets": [
            _record("alm_ai_model_digital_asset", f"model:{k}", v)
            for k, v in config["models"].items()
        ],
    }
    links = []

    def link(parent: str, relationship: str, child: str) -> None:
        links.append({"parent": parent, "relationship": relationship, "child": child})

    for v in config["capabilities"].values():
        link(v["name"], "Provided by::Provides", app["name"])
    link(app["name"], "Consumes::Consumed by", service["name"])
    for v in config["components"].values():
        link(service["name"], "Depends on::Used by", v["name"])
        link(v["name"], "Runs on::Runs", config["infrastructure"][v["host"]]["name"])
    for v in config["agents"].values():
        link(service["name"], "Depends on::Used by", v["name"])
        link(v["name"], "Runs on::Runs", config["infrastructure"]["mac"]["name"])
    out["relationships"] = links
    # An AI asset and its CI are joined in cmdb_rel_asset_ci, which is not a CI relationship.
    out["asset_links"] = [
        {"parent": v["name"], "relationship": "cmdb_rel_asset_ci", "child": v["name"]}
        for v in config["agents"].values()
    ]
    return out


def write(config: dict, folder: Path) -> list[Path]:
    problems = missing(config) + unfit(config)
    if problems:
        raise ValueError("; ".join(problems))
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for name, rows in build(config).items():
        path = folder / f"{name}.csv"
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, LINK if name in LINK_FILES else RECORD)
            writer.writeheader()
            writer.writerows(rows)
        files.append(path)
    return files


def main() -> None:
    for path in write(yaml.safe_load(CONFIG.read_text()), Path.cwd() / OUT):
        print(path)


if __name__ == "__main__":
    main()
