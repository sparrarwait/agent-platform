"""Build the learning area: one page, from learn/ and the platform's real settings (B180).

    python -m agent_platform.learning.build --out learning.html
    python -m agent_platform.learning.build --readme    rewrite the README's part of it

The words are written by hand in learn/. Everything that could go out of date comes from the
settings instead: which agents exist and what each may do, the spending limit, how long a pass
lasts, and whether each decision is running yet. The page is a single file with no server and no
network requests. It shows no live data, and links to Grafana for that.

The README's description of the parts is written from the same map, between two markers, and a
test fails when the two differ, so they can't drift apart.
"""

from __future__ import annotations

import argparse
import inspect
import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml

from agent_platform import context, domain_files
from agent_platform.agents.chaos.attempts import ATTEMPTS
from agent_platform.appliance import render
from agent_platform.compliance import DECISIONS, ENFORCEMENT, ROOT
from agent_platform.evals import ops as ops_evals
from agent_platform.host import loops
from agent_platform.identity import registry as registry_mod
from agent_platform.identity.registry import Registry
from agent_platform.investment import backtest, paper
from agent_platform.learning import gateway
from agent_platform.reporting import prices

LEARN = ROOT / "learn"
README = ROOT / "README.md"
MARKERS = ("<!-- learn:start (made from learn/map.yaml by agent_platform.learning.build) -->", "<!-- learn:end -->")
ZONES = {"mac": "On the Mac", "oracle": "In Oracle's data centre", "outside": "Outside", "base": "What it all rests on"}
FIELD = re.compile(r"\{([a-z_]+)\}")
STATES = {"planned": "Agreed, not built", "built": "Built, not running yet", "deployed": "Running"}
SERVICES = {
    "metrics": "read measurements", "logs": "read logs", "alerts": "read alerts",
    "journal": "read and write the journal", "journal-own": "write the journal and read its own entries",
    "notes": "send you notes", "killswitch-engage": "turn the kill switch on",
}


def facts(registry: Registry) -> dict[str, str]:
    """What {name} in the text turns into."""
    mac = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())
    cap = inspect.signature(render.litellm_config).parameters["monthly_cap_usd"].default
    limits = context.load()
    return {
        "cap": f"{cap:g}",
        "attempts": str(len(ATTEMPTS)),
        "eval_cases": str(len(ops_evals.load(ROOT / "config/ops-eval.yaml"))),
        "model_cases": str(len(yaml.safe_load((ROOT / "config/model-eval.yaml").read_text())["cases"])),
        "news_days": str(limits.max_age_days["news_claim"]),
        "note_days": str(limits.max_age_days["agent_note"]),
        "memory_macos": str(mac["macos_reserve_gb"]),
        "memory_models": str(mac["model_budget_gb"]),
        "memory_boxes": str(mac["colima_memory_gb"]),
        "cpus": str(mac["colima_cpus"]),
        "disk": str(mac["colima_disk_gb"]),
        "mounts": ", ".join(mac["colima_mounts"]),
        "minutes": str(registry.certificate_lifetime_minutes),
        "variant": mac["local_model_variant"].replace("bit", "-bit"),
        "news_sites": str(len(registry.agents["news"].egress)),
        "broker_gateway": "on" if registry.broker_gateway.live else "off",
        "paper": "on" if yaml.safe_load((ROOT / "config/paper-portfolios.yaml").read_text())["live"] else "off",
        "paper_money": f"{paper.START:,.0f}",
        "shares": str(prices.SHARES),
        "trade_cost": f"{backtest.COST * 100:g}",
        "max_position": f"{backtest.MAX_POSITION * 100:g}",
        "max_invested": f"{backtest.MAX_INVESTED * 100:g}",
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
    return {d: STATES[states[d]["state"]] for d in sorted(live)}  # the same page every time


def policies(registry: Registry) -> list[dict[str, Any]]:
    """What each agent that is on may do, as the gateway sees it."""
    return [{
        "name": a.name,
        "sites": list(a.egress),
        "claude": a.claude_budget_usd_month > 0,
        "services": [SERVICES[s] for s in a.services],
    } for a in registry.agents.values() if a.live]


def register(registry: Registry) -> list[dict[str, Any]]:
    """Every agent there is, on or off, and then the ideas."""
    real = [(a, "On" if a.live else "Off") for a in registry.agents.values()]
    return [{"name": a.name, "does": a.description, "level": a.permission_level, "state": state}
            for a, state in [*real, *((p, "Idea") for p in registry.planned)]]


def dials() -> dict[str, list[int]]:
    """Each setting a strategy test may vary: what it is now, and the lowest and highest allowed."""
    now = asdict(backtest.Settings())
    return {name: [now[name], low, high] for name, (low, high) in backtest.RANGES.items()}


class Stored:
    """A model that gives one stored answer, so that a page can show how the real marking took it."""

    def __init__(self, answer: str) -> None:
        self.answer = answer

    def count_tokens(self, system: str, user: str) -> int:
        return len(system + user) // 3

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self.answer}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


def marked(shown: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Stored answers from the ops agent's tests (B171), each with what the marking code says about it."""
    cases = {c.id: c for c in ops_evals.load(ROOT / "config/ops-eval.yaml")}
    result = []
    for item in shown:
        case = cases[item["case"]]
        kind, _, number = item["answer"].partition(" ")
        answer = case.answers["bad"][int(number) - 1] if kind == "bad" else case.answers["good"]
        text = answer if isinstance(answer, str) else json.dumps(answer)
        failed = ops_evals.run_case(case, "local", Stored(text), context.load(), 1.0, ROOT / "prompts").failed
        lines = [answer] if isinstance(answer, str) else [
            answer["probably"], answer["checked"], answer["do"],
            f"Stop the agents: {'yes' if answer['engage_kill_switch'] else 'no'}."]
        result.append({"scene": item["scene"], "lines": lines, "failed": list(failed)})
    return result


def attempts(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Everything the chaos agent tries (B186), under the first heading that fits its name."""
    found: dict[str, list[str]] = {g["name"]: [] for g in groups} | {"Anything else": []}
    for a in ATTEMPTS:
        name = next((g["name"] for g in groups if a.name.startswith(tuple(g["starts"]))), "Anything else")
        found[name].append(a.what.replace("Chris", "you"))
    return [{"name": name, "what": what} for name, what in found.items() if what]


def topics(values: dict[str, str]) -> dict[str, Any]:
    pages = load("topics", values)
    for page in pages.values():
        if "marks" in page:
            page["marks"] = marked(page["marks"])
        if "attempts" in page:
            page["attempts"] = attempts(page["attempts"])
    return dict(sorted(pages.items(), key=lambda p: p[1]["order"]))


def megabytes(limit: str) -> int:
    """A compose memory limit, such as 256m or 2g."""
    return int(limit[:-1]) * {"m": 1, "g": 1024}[limit[-1]]


def containers() -> list[dict[str, Any]]:
    """Every container, as the compose files start it (B326)."""
    found = []
    for file in sorted((ROOT / "mac").glob("*/compose.yaml")):
        for name, s in yaml.safe_load(file.read_text())["services"].items():
            found.append({
                "name": name,
                "stack": file.parent.name,
                "image": s["image"].split("@")[0].split("/")[-1],
                "pinned": "@sha256:" in s["image"],
                "memory": megabytes(s["mem_limit"]),
                "always": s.get("restart") != "no",
                "networks": s.get("networks", ["default"]),
                "doors": [str(p).rsplit(":", 1)[0] for p in s.get("ports", [])],
                "locks": [key for key, on in {
                    "read_only": s.get("read_only") is True,
                    "no_new_privileges": "no-new-privileges:true" in s.get("security_opt", []),
                    "cap_drop": "ALL" in s.get("cap_drop", []),
                    "memory": "mem_limit" in s,
                    "processes": "pids_limit" in s,
                }.items() if on],
            })
    return found


def domains() -> list[dict[str, Any]]:
    """Each domain's page, made from its signed-off file (config/domains/), in the roadmap's order."""
    roadmap = yaml.safe_load((ROOT / "roadmap/items.yaml").read_text())
    items = {i["id"]: i for i in roadmap["items"]}
    covers = {p["id"]: p.get("covers", {}).get("containers", [])
              for p in yaml.safe_load((LEARN / "map.yaml").read_text())["parts"]}
    found = []
    for key in roadmap["domains"]:
        d = domain_files.read(ROOT, key)
        owned = [*d["owns"]["parts"], *d["owns"]["agents"]]
        found.append({
            "id": key,
            "name": d["name"],
            "purpose": d["purpose"],
            "everywhere": d["runs_through"],
            "principles": d["principles"],
            "parts": d["explains"],
            "today": d["today"],
            "history": d["history"],
            # What the ideas and containers are matched on: the parts and agents this domain owns.
            "owns": sorted({*owned, *(x["id"] for x in d["explains"])}),
            "containers": sorted({*d["owns"]["agents"], *(c for p in d["owns"]["parts"] for c in covers.get(p, []))}),
            "roadmap": [{"name": i["name"], "what": i.get("what", ""), "state":
                         "Built" if i.get("built") or "done" in i else "Partly built" if i.get("partly") else
                         i.get("state", "Not started")} for i in (items[r] for r in d["owns"]["roadmap"])],
            "depends": [{"id": x["domain"], "for": x["for"]} for x in d["depends_on"]],
        })
    return found


def with_paths(found: list[dict[str, Any]], values: dict[str, str]) -> list[dict[str, Any]]:
    """Adds the way through a domain (learn/domains/) to those that have one: its subjects, in order."""
    paths = load("domains", values)
    if unknown := set(paths) - {d["id"] for d in found}:
        raise ValueError(f"learn/domains/ has a file for no domain: {sorted(unknown)}")
    return [{**d, "path": paths.get(d["id"])} for d in found]


def if_it_fails(measure: dict[str, Any], tiers: dict[str, str]) -> str:
    """What a miss does, worked out from the merge gate or the alerts' tiers, so it can't go stale."""
    if "gate" in measure:
        return "Nothing merges"
    found = {tiers[a] for a in measure.get("alerts", [])}
    said = [words for tier, words in (("urgent", "Telegram at once"), ("digest", "the daily digest")) if tier in found]
    if said:
        words = " or ".join(said)
        return words[0].upper() + words[1:]
    if measure["loop"] != "half":
        return "Nothing yet"
    return "Advice for now" if measure["runs"] == "every change" else "Waits for you"


def checks() -> dict[str, Any]:
    """Every measure as a fitness function: what it protects, when it runs and what a miss does."""
    rules = yaml.safe_load((ROOT / "mac/monitoring/rules/platform.yml").read_text())
    tiers = {r["alert"]: r["labels"]["tier"] for g in rules["groups"] for r in g["rules"] if "alert" in r}
    states = yaml.safe_load(ENFORCEMENT.read_text())
    return {
        "items": [{**{k: m[k] for k in ("protects", "what", "bar", "runs", "loop")}, "fails": if_it_fails(m, tiers),
                   "acts": m.get("acts", "")} for m in loops.register(ROOT)],
        "tested": sum(1 for d in states.values() if d.get("tests")),
        "reviewed": sum(1 for d in states.values() if not d.get("tests")),
    }


def comment_on(data: dict[str, Any]) -> dict[str, Any]:
    """What the app needs to take a comment or a mark: the pages' names, the ideas and the questions (B328)."""
    pages = {key: part["name"] for key, part in ((p["id"], p) for p in data["map"]["parts"])}
    for group in ("topics", "agents", "views"):
        pages |= {key: page.get("name") or page.get("title") for key, page in data[group].items()}
    pages |= {f"domain-{d['id']}": f"{d['name']} (domain)" for d in data["domains"]}
    ideas = [{"id": f"idea-{n}", "name": i["name"], "what": i["means"]}
             for n, i in enumerate(i for g in data["concepts"]["groups"] for i in g["ideas"])]
    # As learn/page.html names a question: its page, then its own words.
    questions = [f"{page['id']}|{x['q']}" for group in ("pages", "topics", "agents", "views")
                 for page in data[group].values() for x in page["what_if"]]
    return {"pages": {"map": "The learning area as a whole", **pages}, "ideas": ideas, "questions": questions,
            "explainers": [{key: e[key] for key in ("id", "name", "ask", "points")} for e in explainer_files(facts(registry_mod.load()))]}


def explainer_files(values: dict[str, str]) -> list[dict[str, Any]]:
    """The topics to explain from memory (learn/explainers/), with the points a good answer includes."""
    return list(load("explainers", values).values())


def load(folder: str, values: dict[str, str]) -> dict[str, Any]:
    return {p.stem: fill(yaml.safe_load(p.read_text()), values) for p in sorted((LEARN / folder).glob("*.yaml"))}


def the_map(values: dict[str, str]) -> dict[str, Any]:
    """The map, with what each part is for and what is lost without it taken from its domain's file (B285)."""
    held = yaml.safe_load((LEARN / "map.yaml").read_text())
    words = domain_files.described(ROOT)
    for part in held["parts"]:
        part |= {"what": words[part["id"]]["what"], "without": words[part["id"]]["without"]}
    return fill(held, values)


def agent_pages(values: dict[str, str]) -> dict[str, Any]:
    """Each agent's page, with its one line on what the agent is for taken from its domain's file."""
    words = domain_files.described(ROOT)
    return fill({key: {**page, "what": words[key]["what"]} for key, page in load("agents", values).items()}, values)


def readme_block() -> str:
    """The map's one-sentence answers, for the README. `you` is about the person, so it is left out."""
    parts = the_map(facts(registry_mod.load()))["parts"]
    lines = [MARKERS[0], ""]
    for zone, title in ZONES.items():
        lines += [f"**{title}**", "", "| Part | What it does | Without it |", "|---|---|---|"]
        lines += [f"| [{p['name']}](learn/components/{p['id']}.yaml) | {p['what']} | {p['without']} |"
                  for p in parts if p["zone"] == zone]
        lines.append("")
    return "\n".join([*lines, MARKERS[1]])


def with_block(readme: str) -> str:
    before, rest = readme.split(MARKERS[0])
    return before + readme_block() + rest.split(MARKERS[1])[1]


def left_out() -> dict[str, Any]:
    """The decisions no page explains (B183), gathered from the domain files (B286)."""
    said = yaml.safe_load((LEARN / "plumbing.yaml").read_text())
    if set(said) != {"intro", "why"}:
        raise ValueError("learn/plumbing.yaml holds the reasons only. A decision goes in its domain's file")
    files = sorted((LEARN.parent / "config/domains").glob("*.yaml"))
    owned = [yaml.safe_load(f.read_text())["owns"].get("left_out", {}) for f in files]
    if unknown := {why for one in owned for why in one} - set(said["why"]):
        raise ValueError(f"left_out under a reason that learn/plumbing.yaml doesn't give: {sorted(unknown)}")
    groups = []
    for key, why in said["why"].items():
        items = [item for one in owned for item in one.get(key, {}).items()]
        groups.append({"why": why, "items": dict(sorted(items, key=lambda item: int(item[0][1:])))})
    return {"intro": said["intro"], "groups": groups}


def content(registry: Registry | None = None) -> dict[str, Any]:
    registry = registry or registry_mod.load()
    values = facts(registry)
    return {
        "map": the_map(values),
        "pages": load("components", values),
        "topics": topics(values),
        "agents": agent_pages(values),
        "domains": with_paths(fill(domains(), values), values),
        "views": load("views", values),
        # The topics only. Their points stay out of this page, or it would give the answers away.
        "explainers": [{"id": e["id"], "name": e["name"], "pages": sorted({p["page"] for p in e["points"]})}
                       for e in explainer_files(values)],
        "containers": containers(),
        "vm_memory": int(values["memory_boxes"]) * 1024,
        "concepts": fill(yaml.safe_load((LEARN / "concepts.yaml").read_text()), values),
        "papers": yaml.safe_load((LEARN / "papers.yaml").read_text())["papers"],
        "plumbing": fill(left_out(), values),
        "budget": {"most": context.load().agents["ops"].input_tokens["local"], "window": context.load().windows["local"]},
        "dials": dials(),
        "states": decision_states(),
        "policies": policies(registry),
        "off": [a.name for a in registry.agents.values() if not a.live],
        "register": register(registry),
        "checks": checks(),
        "simulator": gateway.simulator(registry),
    }


def page(data: dict[str, Any]) -> str:
    template = (LEARN / "page.html").read_text()
    # "<" is escaped so that no text can close the script element it sits in.
    return template.replace("__CONTENT__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--out", type=Path, help="write the learning page here, or - to print it")
    what.add_argument("--readme", action="store_true", help="rewrite the README's part of it")
    what.add_argument("--comments", action="store_true", help="print the pages and ideas a comment may name, as JSON")
    args = parser.parse_args()
    if args.readme:
        README.write_text(with_block(README.read_text()))
        print(f"wrote {README}")
    elif args.comments:
        print(json.dumps(comment_on(content()), ensure_ascii=False))
    elif str(args.out) == "-":
        print(page(content()))
    else:
        args.out.write_text(page(content()))
        print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
