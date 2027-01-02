"""The roadmap's items and their domains, as the app reads them (decision B287).

An item's domain is the file in `config/domains/` that calls it home, so `roadmap/items.yaml` doesn't say
it again. The app still calls a group an epic in its own file and code, so that what Chris already keeps
there is read as it is.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml


def grouped(root: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Every item with its domain, and the domains in the order the roadmap starts with."""
    listed = yaml.safe_load((root / "roadmap/items.yaml").read_text())
    domains = {f.stem: yaml.safe_load(f.read_text()) for f in (root / "config/domains").glob("*.yaml")}
    order = listed["domains"]
    if sorted(order) != sorted(domains):
        raise ValueError("roadmap/items.yaml: `domains:` must name each file in config/domains/ once")
    home = {item: name for name, domain in domains.items() for item in domain["owns"]["roadmap"]}
    items = []
    for item in listed["items"]:
        if "epic" in item:
            raise ValueError(f"{item['id']}: take out `epic:`. Its domain is the file in config/domains/ that owns it")
        if item["id"] not in home:
            raise ValueError(f"{item['id']}: add it to `owns: roadmap:` in one file in config/domains/")
        items.append({**item, "epic": home[item["id"]]})
    headings = [{"id": d, "name": domains[d]["name"], "what": " ".join(domains[d]["purpose"].split())} for d in order]
    return items, headings


# The agents that go looking for things, by the name Chris knows them by, and where what they find shows today.
SCOUTS = {
    "crazy-dave": ("Crazy Dave", "His strategy ideas are in Grafana, on the Mac.", ""),
    "news": ("News scout", "What it picked is in the weekly digest.", "/digest"),
    "architecture-scout": ("AI scout", "Its field map is a file on the Mac.", ""),
    "model-scout": ("Model scout", "Its lists are on the Models report, on the Mac.", ""),
}


def areas(root: Path) -> list[dict[str, Any]]:
    """What the app's area pages say, all of it from each domain's file, so a new area appears by itself."""
    from agent_platform import domain_files  # it reads the platform's settings, which only the Mac's own copy has

    live = {a["name"]: a["live"] for a in yaml.safe_load((root / "config/agents.yaml").read_text())["agents"]}
    made = []
    for heading in grouped(root)[1]:
        held = domain_files.read(root, heading["id"])
        parts = [{"name": e["name"], "what": e.get("what", ""), "does": e["does"], "does_not": e["does_not"],
                  "if_it_fails": " ".join(e["if_it_fails"].split()), "on": live.get(e["id"])} for e in held["explains"]]
        said = {e["id"]: e for e in held["explains"]}
        scouts = [{"agent": agent, "name": name, "found": found, "go": go, "on": live[agent],
                   "job": said.get(agent, {}).get("what", ""), "never": said.get(agent, {}).get("does_not", [])}
                  for agent, (name, found, go) in SCOUTS.items() if agent in held["owns"]["agents"]]
        made.append({**heading, "principles": [p["says"] for p in held["principles"]], "parts": parts, "scouts": scouts,
                     "decisions": held["owns"].get("decisions", [])})
    return made


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("part", choices=("items", "epics", "areas", "pages"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    if args.part == "areas":
        made: Any = areas(root)
    elif args.part == "pages":
        made = {k: " ".join(v.split()) for k, v in yaml.safe_load((root / "config/pages.yaml").read_text()).items()}
    else:
        items, headings = grouped(root)
        made = items if args.part == "items" else headings
    print(json.dumps(made, ensure_ascii=False))


if __name__ == "__main__":
    main()
