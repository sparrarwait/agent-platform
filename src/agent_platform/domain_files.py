"""Reading a domain's file (decisions B285 and B375).

A name in braces is a live value, looked up in the setting it comes from, so that nobody types it twice.
"""

from __future__ import annotations

import inspect
import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from agent_platform.appliance import render

PART = re.compile(r"(?:does|not|fails|code)-(.+)")
FEW = 5  # decisions in a group, which have no part of their own to sit with
UNBUILT = "Not built yet."


def live_values(root: Path) -> dict[str, str]:
    models = yaml.safe_load((root / "config/models.yaml").read_text())["models"]
    [local] = [m["name"] for m in models if m["runs"] == "mac" and m["status"] == "in use"]
    minutes = yaml.safe_load((root / "config/agents.yaml").read_text())["certificate_lifetime_minutes"]
    cap = inspect.signature(render.litellm_config).parameters["monthly_cap_usd"].default
    return {"{local_model}": local, "{minutes}": str(minutes), "{cap}": f"{cap:g}"}


def read(root: Path, name: str) -> dict[str, Any]:
    text = (root / f"config/domains/{name}.yaml").read_text()
    for gap, value in live_values(root).items():
        text = text.replace(gap, value)
    return yaml.safe_load(text)


def described(root: Path) -> dict[str, dict[str, str]]:
    """What each part and agent is for, in the words its domain's file gives it: the one place they are written."""
    files = sorted((root / "config/domains").glob("*.yaml"))
    entries = [e for f in files for e in read(root, f.stem)["explains"]]
    return {e["id"]: {k: e[k] for k in ("what", "without") if k in e} for e in entries}


def lines(held: Mapping[str, Any]) -> dict[str, str]:
    """Each line of a file that answers something, under its own name (B278)."""
    made = {"purpose": held["purpose"].strip()}
    made |= {f"principle-{p['decision']}": p["says"] for p in held["principles"]}
    for entry in held["explains"]:
        who, key = entry["name"], entry["id"]
        made[f"does-{key}"] = f"{who}. It does: {' '.join(entry['does'])}"
        # Each line says "not" itself: under one heading the model copied a line and left the "not" behind.
        made[f"not-{key}"] = f"{who}. {' '.join(f'It does not {line[0].lower()}{line[1:]}' for line in entry['does_not'])}"
        made[f"fails-{key}"] = f"{who}. If it fails: {' '.join(entry['if_it_fails'].split())}"
        made[f"code-{key}"] = f"{who}. Its code is in: {', '.join(entry['code'])}"
    made |= {f"decision-{b}": says for b, says in held["today"].items()}
    made |= {f"past-{b}": says for b, says in held["history"].items()}
    made |= {f"depends-{d['domain']}": f"{held['name']} depends on {d['domain']}: {d['for']}" for d in held["depends_on"]}
    return made


def groups(known: Mapping[str, str]) -> list[list[str]]:
    """Every line of a file in one group, so that what a part does and doesn't do are read together."""
    held: dict[str, list[str]] = {}
    seen: Counter[str] = Counter()
    for key in known:
        kind = key.split("-", 1)[0]
        if part := PART.fullmatch(key):
            name = f"part {part[1]}"
        elif kind in ("decision", "past"):
            name = f"{kind} {seen[kind] // FEW}"
            seen[kind] += 1
        else:
            name = "depends" if kind == "depends" else "purpose"
        held.setdefault(name, []).append(key)
    return list(held.values())


def whole(known: Mapping[str, str]) -> str:
    """The whole file as the model reads it."""
    return "\n\n".join("\n".join(known[k] for k in keys) for keys in groups(known))


def corrections(root: Path, held: Mapping[str, Any]) -> list[str]:
    """What the platform's own records say where a file disagrees with them. The records are right.

    The tests stop a disagreement from being merged, so this is for a file and records that came apart later.
    """
    record = yaml.safe_load((root / "docs/decisions/enforcement.yaml").read_text())
    live = {a["name"]: a["live"] for a in yaml.safe_load((root / "config/agents.yaml").read_text())["agents"]}
    found = [f"{b} is built." for b, says in held["today"].items() if says.endswith(UNBUILT) and record[b]["state"] != "planned"]
    for entry in held["explains"]:
        name = entry["id"]
        if name in live and ("switched off" in " ".join(entry["does"])) == live[name]:
            found.append(f"The agent {name} is switched {'on' if live[name] else 'off'}.")
    return found
