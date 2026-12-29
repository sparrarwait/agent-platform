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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("part", choices=("items", "epics"))
    args = parser.parse_args()
    items, headings = grouped(Path(__file__).resolve().parents[3])
    print(json.dumps(items if args.part == "items" else headings, ensure_ascii=False))


if __name__ == "__main__":
    main()
