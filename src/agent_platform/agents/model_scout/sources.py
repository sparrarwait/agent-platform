"""The model scout's three sources (decision B218), and the checks that need no model.

- Hugging Face, where open models are published: the lists and pages behind its public API (see field.py).
- vllm-metal's own list of the model families it runs.
- The change log of Inspect Evals, a public collection of tests founded with the UK AI Security Institute.

A page in an unexpected shape is the site's trouble (SiteError), never a guess.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_platform.agents.web import SiteError, one_line

HUB = "https://huggingface.co"
SUPPORTED = "https://raw.githubusercontent.com/vllm-project/vllm-metal/main/docs/supported_models.md"
TESTS = "https://raw.githubusercontent.com/UKGovernmentBEIS/inspect_evals/main/CHANGELOG.md"
LISTS = ("trendingScore", "downloads")  # what people talk about, and what they use
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
_MOST_CARD = 4_500  # characters, inside the 1,500 tokens one block may have (B116)


@dataclass(frozen=True)
class Family:
    name: str
    experimental: bool


def read_json(page: str, where: str) -> Any:
    try:
        return json.loads(page)
    except ValueError as exc:
        raise SiteError(f"{where}: not JSON") from exc


def card(get: Callable[[str], str], name: str) -> str:
    """The start of the page its maker wrote, as plain words."""
    page = get(f"{HUB}/{name}/raw/main/README.md")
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
