"""One domain and what it is judged against (decision B271).

The trial that judged ideas with these is closed (B274). The question test (questions.py) reads the
domain through them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from agent_platform.pages import domain


def entries(root: Path) -> list[dict[str, Any]]:
    """Today's roadmap, and what is running as the big test lists it."""
    def state(item: Mapping[str, Any]) -> str:
        return "running" if item.get("built") or item.get("done") else "parked" if item.get("parked") else "planned"

    roadmap = [{"id": i["id"], "name": i["name"], "what": i.get("what", ""), "state": state(i)}
               for i in yaml.safe_load((root / "roadmap/items.yaml").read_text())["items"] if i["kind"] != "gate"]
    running = [{k: e[k] for k in ("id", "name", "what", "state")}
               for e in yaml.safe_load((root / "config/study-eval.yaml").read_text())["entries"] if e["shelf"] == "running"]
    return [e | {"shelf": "roadmap"} for e in roadmap] + [e | {"shelf": "running"} for e in running]


GAPS = {"{cap}": "5", "{broker_gateway}": "off"}  # what the learning page leaves open: B50's limit, and B163's switch

WAYS = ("cards", "page")  # what the Mac's model answers. Code and Claude are asked elsewhere


class Trial:
    def __init__(self, root: Path, name: str, corrections: Sequence[Mapping[str, str]] = ()):
        self.entries, self.corrections = entries(root), corrections
        self.rules = {r["id"]: r["says"] for r in yaml.safe_load((root / "config/study-eval.yaml").read_text())["rules"]}
        self.domain = domain.load(root / "config/domains" / f"{name}.yaml", [e["id"] for e in self.entries])
        self.cards = {c["id"]: c for c in self.domain["cards"]}
        self.learning = yaml.safe_load((root / "learn/components" / f"{self.domain['page']}.yaml").read_text())
        self.prompt = (root / "prompts/domain/judge.md").read_text()
        self.find = (root / "prompts/study/find.md").read_text()
        self.code = Path(domain.__file__).read_text()

    def shown(self, one: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The entries this idea is judged against."""
        hidden = set(one.get("hide", []))
        if unknown := hidden - {e["id"] for e in self.entries}:
            raise ValueError(f"{one['id']} hides no real entry: {', '.join(sorted(unknown))}")
        return [e for e in self.entries if e["id"] not in hidden]

    def questions(self, one: Mapping[str, Any], close: Sequence[domain.Entry]) -> dict[str, str]:
        """What each way of asking puts to a model, with the closest entries already found."""
        idea, shown = one["idea"], self.shown(one)
        page = domain.page(self.domain, self.learning, shown)
        for gap, value in GAPS.items():
            page = page.replace(gap, value)
        return {"cards": domain.pack(idea, close, self.domain, self.rules, self.corrections),
                "page": domain.with_page(idea, close, page, self.rules),
                "claude": domain.with_page(idea, shown, page, self.rules)}
