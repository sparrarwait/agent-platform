"""The model registry in config/models.yaml, checked (decisions B215 and B216).

It holds what the journal can't: why a model was considered, where a test came from, and which
judgement an agent pays Claude for. `standing` works out, from that, which agents keep to B215.
Read from the checkout only, by CI and by the nightly facts for the reporting app.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from agent_platform.identity.registry import Agent, Registry

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "models.yaml"
STATUSES = ("in use", "set up", "candidate", "watching", "tried", "turned down")
USES = ("using", "planned", "not yet")
MODEL = {"id", "name", "runs", "maker", "licence", "size_gb", "weights", "status", "why", "source", "checked"}
TEST = {"id", "name", "from", "use", "what", "origin", "gap", "decision", "source"}
JOB = {"agent", "job", "by", "judgement", "test"}
APPROACH = {"id", "name", "what", "applies", "status", "source", "checked"}
MACHINE = {"id", "name", "why", "opens", "limit", "source", "checked"}
LISTED = {"model", "list", "group", "why", "checked"}
LISTS, GROUPS = ("test", "wait", "compress", "discount"), ("should", "might", "resize")
APPROACH_STATUSES = ("to try", "tried", "watching", "blocked")
_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,39}")
MEETS, NOT_YET, NO_MODEL = "Keeps to it", "Not yet", "Uses no model"


class CatalogueError(ValueError):
    pass


@dataclass(frozen=True)
class Catalogue:
    models: list[dict[str, Any]]
    tests: list[dict[str, Any]]
    jobs: list[dict[str, Any]]
    approaches: list[dict[str, Any]]
    machines: list[dict[str, Any]]
    lists: list[dict[str, Any]]


def _text(entry: dict[str, Any], names: tuple[str, ...], where: str) -> None:
    for name in names:
        if not isinstance(entry[name], str) or not entry[name].strip() or len(entry[name]) > 400:
            raise CatalogueError(f"{where}: {name} must be 1 to 400 characters")


def _entries(data: Any, name: str, keys: set[str]) -> list[dict[str, Any]]:
    held = data[name]
    if not isinstance(held, list) or not held or not all(isinstance(e, dict) and set(e) == keys for e in held):
        raise CatalogueError(f"{name}: each entry needs exactly {sorted(keys)}")
    return held


def _link(entry: dict[str, Any], where: str) -> None:
    if not isinstance(entry["source"], str) or not entry["source"].startswith("https://"):
        raise CatalogueError(f"{where}: source must be an https link")


def load(path: Path = DEFAULT_PATH) -> Catalogue:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", "models", "tests", "jobs", "approaches", "machines", "lists"} or data["version"] != 1:
        raise CatalogueError("needs version 1, models, tests, jobs, approaches, machines and lists")
    models, tests, jobs = _entries(data, "models", MODEL), _entries(data, "tests", TEST), _entries(data, "jobs", JOB)
    approaches, machines = _entries(data, "approaches", APPROACH), _entries(data, "machines", MACHINE)
    for name, held in (("models", models), ("tests", tests), ("approaches", approaches), ("machines", machines)):
        ids = [e["id"] for e in held]
        if not all(isinstance(i, str) and _ID.fullmatch(i) for i in ids) or len(set(ids)) != len(ids):
            raise CatalogueError(f"{name}: every id must be short, lower-case and used once")
    for m in models:
        _text(m, ("name", "maker", "licence", "why"), m["id"])
        _link(m, m["id"])
        if m["runs"] not in ("mac", "claude") or m["status"] not in STATUSES or type(m["checked"]) is not date:
            raise CatalogueError(f"{m['id']}: runs, status or checked is wrong")
        if m["status"] in ("in use", "set up", "candidate", "tried") and not m["weights"]:
            raise CatalogueError(f"{m['id']}: a model that is {m['status']} needs the exact name of its weights")
    for t in tests:
        _text(t, ("name", "what", "origin", "gap"), t["id"])
        if t["from"] not in ("ours", "outside") or t["use"] not in USES:
            raise CatalogueError(f"{t['id']}: from or use is wrong")
        if t["from"] == "outside":
            _link(t, t["id"])
    known = {t["id"] for t in tests}
    for j in jobs:
        where = f"{j['agent']}: {j['job']}"
        _text(j, ("agent", "job"), where)
        if j["by"] not in ("local", "claude"):
            raise CatalogueError(f"{where}: by must be local or claude")
        if j["by"] == "claude":
            _text(j, ("judgement",), where)
        elif j["judgement"] is not None:
            raise CatalogueError(f"{where}: only a job for Claude names a judgement")
        if j["test"] is not None and j["test"] not in known:
            raise CatalogueError(f"{where}: no such test as {j['test']}")
    for a in approaches:
        _text(a, ("name", "what", "applies"), a["id"])
        _link(a, a["id"])
        if a["status"] not in APPROACH_STATUSES or type(a["checked"]) is not date:
            raise CatalogueError(f"{a['id']}: status or checked is wrong")
    for m in machines:
        _text(m, ("name", "why", "opens", "limit"), m["id"])
        _link(m, m["id"])
        if type(m["checked"]) is not date:
            raise CatalogueError(f"{m['id']}: checked must be a date")
    lists = _entries(data, "lists", LISTED)
    for m in lists:
        _text(m, ("model", "why"), str(m["model"]))
        if m["list"] not in LISTS or m["group"] not in GROUPS or type(m["checked"]) is not date:
            raise CatalogueError(f"{m['model']}: list, group or checked is wrong")
    if len({m["model"] for m in lists}) != len(lists):
        raise CatalogueError("lists: a model is on two lists")
    return Catalogue(models, tests, jobs, approaches, machines, lists)


def check_agents(catalogue: Catalogue, registry: Registry) -> None:
    """An agent may have Claude money only for a judgement it names, and must have some if it names one (B215)."""
    unknown = {j["agent"] for j in catalogue.jobs} - set(registry.agents)
    if unknown:
        raise CatalogueError(f"config/models.yaml has jobs for agents that don't exist: {sorted(unknown)}")
    paid = {j["agent"] for j in catalogue.jobs if j["by"] == "claude"}
    for agent in registry.agents.values():
        if agent.claude_budget_usd_month and agent.name not in paid:
            raise CatalogueError(f"{agent.name} has a Claude budget: name the judgement it pays for in config/models.yaml")
        if agent.name in paid and not agent.claude_budget_usd_month:
            raise CatalogueError(f"{agent.name} names a judgement for Claude, but has no budget to ask it")


def standing(catalogue: Catalogue, agent: Agent) -> tuple[str, str]:
    """Whether an agent keeps to B215, and why."""
    jobs = [j for j in catalogue.jobs if j["agent"] == agent.name]
    if not jobs:
        return NO_MODEL, "Plain code does everything."
    untested = [j["job"] for j in jobs if j["test"] is None]
    if asked := [j["job"] for j in jobs if j["by"] == "claude" and j["test"] is None]:
        return NOT_YET, f"No test shows whether the Mac's model could take this from Claude: {'; '.join(asked)}."
    if untested:
        return MEETS, f"It asks Claude nothing it has no test for. Still without a test: {'; '.join(untested)}."
    return MEETS, "Every job has a test that shows which model can do it."
