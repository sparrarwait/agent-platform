"""The model scout's three sources (decision B218), and the checks that need no model.

- Hugging Face, where open models are published: the lists and pages behind its public API.
- vllm-metal's own list of the model families it runs.
- The change log of Inspect Evals, a public collection of tests founded with the UK AI Security Institute.

A page in an unexpected shape is the site's trouble (SiteError), never a guess.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_platform.agents.web import SiteError, one_line, when

HUB = "https://huggingface.co"
SUPPORTED = "https://raw.githubusercontent.com/vllm-project/vllm-metal/main/docs/supported_models.md"
TESTS = "https://raw.githubusercontent.com/UKGovernmentBEIS/inspect_evals/main/CHANGELOG.md"
LISTS = ("trendingScore", "downloads")  # what people talk about, and what they use
PAGE = 100
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
_MOST_CARD = 4_500  # characters, inside the 1,500 tokens one block may have (B116)


@dataclass(frozen=True)
class Listed:
    """One model, as the list shows it."""

    weights: str
    made_from: str  # the maker's original, or ""
    licence: str
    created: datetime
    downloads: int  # in the last 30 days


@dataclass(frozen=True)
class Family:
    name: str
    experimental: bool


def _json(page: str, where: str) -> Any:
    try:
        return json.loads(page)
    except ValueError as exc:
        raise SiteError(f"{where}: not JSON") from exc


def _tag(tags: list[str], start: str) -> str:
    return next((t.removeprefix(start) for t in tags if t.startswith(start)), "")


def listed(get: Callable[[str], str], publisher: str) -> list[Listed]:
    """The publisher's 4-bit models, most talked about first, then most used."""
    found: dict[str, Listed] = {}
    for sort in LISTS:
        ask = urllib.parse.urlencode({"author": publisher, "filter": "4-bit", "sort": sort, "direction": -1, "limit": PAGE})
        data = _json(get(f"{HUB}/api/models?{ask}"), "huggingface.co")
        if not isinstance(data, list) or not data:
            raise SiteError("huggingface.co: no models in the list")
        for entry in data:
            model = _listed(entry, publisher)
            if model:
                found.setdefault(model.weights, model)
    return list(found.values())


def _listed(entry: Any, publisher: str) -> Listed | None:
    if not isinstance(entry, dict) or not isinstance(entry.get("tags"), list):
        raise SiteError("huggingface.co: the list has changed its form")
    name, tags, created = str(entry.get("id")), [t for t in entry["tags"] if isinstance(t, str)], when(entry.get("createdAt"))
    if not _REPO.fullmatch(name) or not name.startswith(f"{publisher}/") or created is None:
        return None
    base = next((t.removeprefix("base_model:") for t in tags if re.fullmatch(rf"base_model:{_REPO.pattern}", t)), "")
    downloads = entry.get("downloads")
    return Listed(name, base, _tag(tags, "license:"), created, downloads if type(downloads) is int else 0)


def size_gb(get: Callable[[str], str], weights: str) -> float | None:
    """The size of its files, or None if anyone must sign something to get them.

    Added up file by file: the site's `usedStorage` counts every version ever uploaded, which made a
    5 GB model look like 10 and a 7 GB one like 50.
    """
    data = _json(get(f"{HUB}/api/models/{weights}"), "huggingface.co")
    if not isinstance(data, dict) or "gated" not in data:
        raise SiteError(f"huggingface.co: no details for {weights}")
    if data["gated"] is not False:
        return None
    files = _json(get(f"{HUB}/api/models/{weights}/tree/main?recursive=true"), "huggingface.co")
    sizes = [f.get("size") for f in files if isinstance(f, dict) and f.get("type") == "file"] if isinstance(files, list) else []
    if not sizes or not all(type(n) is int for n in sizes):
        raise SiteError(f"huggingface.co: no size for {weights}")
    return round(sum(sizes) / 1e9, 1)


def card(get: Callable[[str], str], model: Listed) -> str:
    """The start of the page its maker wrote, as plain words."""
    page = get(f"{HUB}/{model.made_from or model.weights}/raw/main/README.md")
    page = re.sub(r"\A---\n.*?\n---\n", "", page, flags=re.DOTALL)  # settings, not words
    page = re.sub(r"```.*?```|<[^>]*>|!\[[^\]]*\]\([^)]*\)", " ", page, flags=re.DOTALL)
    page = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", page)
    lines = (one_line(line) for line in page.splitlines() if not line.lstrip().startswith("|"))
    return "\n".join(line for line in lines if line)[:_MOST_CARD]


# --- what our model software runs -------------------------------------------------------------------


def families(get: Callable[[str], str]) -> list[Family]:
    """From the tables whose rows say how well each family runs. Rows about other kinds of model are left out."""
    found: dict[str, bool] = {}
    for line in get(SUPPORTED).splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.startswith("|") or len(cells) < 4 or cells[1][:1] not in ("✅", "🔵") or "pooling" in line:
            continue
        parts = [p.strip() for p in re.sub(r"\([^)]*\)", "", cells[0]).split("/")]
        letters = re.match(r"[^\d]*", parts[0])[0]  # type: ignore[index]
        for part in parts:  # "Qwen3.5 / 3.6" is Qwen3.5 and Qwen3.6
            name = letters + part if part[:1].isdigit() else part
            if name:
                found[name] = found.get(name, True) and cells[1].startswith("🔵")
    if len(found) < 5:
        raise SiteError("vllm-metal: the list of models has changed its form")
    return [Family(name, experimental) for name, experimental in found.items()]


def family_of(weights: str, held: Collection[Family]) -> Family | None:
    """The longest family name that the model's own name starts with, or starts a part of it with."""
    name = weights.split("/", 1)[-1].lower()
    fits = []
    for family in held:
        words = re.findall(r"[a-z]+|\d+(?:\.\d+)*", family.name.lower())
        if re.search(r"(?:^|[-_])" + r"[-_ ]?".join(map(re.escape, words)) + r"(?![a-z\d]|\.\d)", name):
            fits.append(family)
    return max(fits, key=lambda f: len(f.name), default=None)


# --- new tests ------------------------------------------------------------------------------------------


def new_tests(get: Callable[[str], str], since: datetime) -> list[str]:
    """One line for each test added in a release since then."""
    released, new, found, releases = None, False, [], 0
    for line in get(TESTS).splitlines():
        if line.startswith("## "):
            head = re.fullmatch(r"## \[[\d.]+\] \S+ (\d{4}-\d{2}-\d{2})", line.strip())
            if head:
                releases += 1
                released = datetime.fromisoformat(head[1]).replace(tzinfo=UTC)
            new = False
        elif line.startswith("### "):
            new = line.strip() == "### New Evals"
        elif new and released and released >= since and line.startswith("- "):
            found.append(one_line(line[2:], 240))
    if not releases:
        raise SiteError("Inspect Evals: the change log has changed its form")
    return found
