"""The Analyse button's test cases, run and marked by code (decision B268)."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agent_platform.evals import ops
from agent_platform.evals.replay import Backend, ModelGone
from agent_platform.pages import analyse


@dataclass(frozen=True)
class Case:
    id: str
    idea: str
    verdict: str
    item: str
    items: tuple[dict[str, Any], ...]
    sha256: str


def load(path: Path) -> list[Case]:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", "items", "cases"} or data["version"] != 1:
        raise ops.CaseError("the case file needs version 1, items and cases")
    items, known = tuple(data["items"]), {i["id"] for i in data["items"]}
    cases = []
    for raw in data["cases"]:
        if set(raw) != {"id", "idea", "verdict", "item"} or raw["verdict"] not in analyse.VERDICTS \
                or (raw["item"] in known) != (raw["verdict"] in analyse.NAMES_AN_ITEM):
            raise ops.CaseError(f"a case needs id, idea, verdict and a matching item: {str(raw)[:80]}")
        sha = hashlib.sha256(json.dumps([raw, list(items)], sort_keys=True).encode()).hexdigest()
        cases.append(Case(**raw, items=items, sha256=sha))
    if not cases or len({c.id for c in cases}) != len(cases):
        raise ops.CaseError("cases are needed, each with its own id")
    return cases


def mark(case: Case, said: str, *, harness: bool = False) -> list[str]:
    """What is wrong with the model's choice, or with `harness` with what code then makes of it."""
    got, problem = analyse.read(said, case.items)
    if got is None:
        return [f"no usable answer: {problem}"]
    if harness:
        got = analyse.settle(got, case.items)
    if (got.verdict, got.item) == (case.verdict, case.item):
        return []
    return [f"said {got.verdict} {got.item}".strip() + f", wanted {case.verdict} {case.item}".rstrip()]


def run_case(case: Case, backend: Backend, system: str, clock: Callable[[], float] = time.monotonic) -> ops.Result:
    start, said = clock(), ""
    try:
        answer = backend.chat(analyse.body(system, analyse.question(case.idea, case.items)))
        said = str(answer["choices"][0]["message"]["content"] or "")
        failed, after = mark(case, said), mark(case, said, harness=True)
    except ModelGone:
        raise
    except Exception as exc:  # noqa: BLE001 - a strange answer fails the case, not the run
        failed = after = [f"crashed: {type(exc).__name__}: {exc}"]
    return ops.Result(case.id, case.sha256, tuple(failed), said[-ops.MOST_ANSWER:], round(clock() - start, 1),
                      harness=tuple(after))
