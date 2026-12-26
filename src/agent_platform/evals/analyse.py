"""The Analyse button's test cases, run and marked by code (decision B268)."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agent_platform.evals import ops
from agent_platform.evals.replay import Backend, ModelGone
from agent_platform.pages import analyse
from agent_platform.pages.asks import listed


@dataclass(frozen=True)
class Case:
    id: str
    idea: str
    verdict: str
    item: str
    items: tuple[dict[str, Any], ...]
    sha256: str
    or_item: str = ""  # a second item that is just as fair an answer


def load(path: Path, roadmap: Path | None = None) -> list[Case]:
    """The cases, on their own short frozen roadmap or with the rest of today's real one added to it."""
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", "items", "cases"} or data["version"] != 1:
        raise ops.CaseError("the case file needs version 1, items and cases")
    items, known = tuple(data["items"]), {i["id"] for i in data["items"]}
    if roadmap:
        rest = listed(yaml.safe_load(roadmap.read_text())["items"])
        items, known = (*items, *(i for i in rest if i["id"] not in known)), known | {i["id"] for i in rest}
    cases = []
    for raw in data["cases"]:
        if set(raw) - {"or_item"} != {"id", "idea", "verdict", "item"} or raw["verdict"] not in analyse.VERDICTS \
                or ("or_item" in raw and (raw["or_item"] not in known or not raw["item"])) \
                or (raw["item"] in known) != (raw["verdict"] in analyse.NAMES_AN_ITEM):
            raise ops.CaseError(f"a case needs id, idea, verdict and a matching item: {str(raw)[:80]}")
        sha = hashlib.sha256(json.dumps([raw, list(items)], sort_keys=True).encode()).hexdigest()
        cases.append(Case(**raw, items=items, sha256=sha))
    if not cases or len({c.id for c in cases}) != len(cases):
        raise ops.CaseError("cases are needed, each with its own id")
    return cases


def mark(case: Case, got: analyse.Analysis, *, harness: bool = False) -> list[str]:
    """What is wrong with the model's choice, or with `harness` with what code then makes of it."""
    if harness:
        got = analyse.settle(got, case.items)
    if got.verdict == case.verdict and got.item in (case.item, case.or_item or case.item):
        return []
    return [f"said {got.verdict} {got.item}".strip() + f", wanted {case.verdict} {case.item}".rstrip()]


def run_case(case: Case, backend: Backend, prompts: Mapping[str, str],
             clock: Callable[[], float] = time.monotonic) -> ops.Result:
    start, said, second = clock(), [], ""
    try:
        got = analyse.analyse(backend.chat, prompts, case.idea, case.items, said)
        failed, after = mark(case, got), mark(case, got, harness=True)
        if not after and case.or_item and got.item == case.or_item:
            second = case.or_item
    except ModelGone:
        raise
    except Exception as exc:  # noqa: BLE001 - a strange answer fails the case, not the run
        failed = after = [f"crashed: {type(exc).__name__}: {exc}"
                          if not isinstance(exc, analyse.Unusable) else str(exc)]
    if after:  # which question went wrong
        after = [f"{after[0]} [{', '.join(said)}]"]
    return ops.Result(case.id, case.sha256, tuple(failed), "; ".join(said)[:ops.MOST_ANSWER],
                      round(clock() - start, 1), harness=tuple(after), second=second)
