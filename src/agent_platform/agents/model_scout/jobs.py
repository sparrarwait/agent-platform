"""The model scout's monthly run (decision B218).

Read what is new; let code drop every model that is too big, unsupported, under the wrong licence or
already in the registry; have the Mac's own model read each remaining maker's page alone, then suggest
at most two for a trial; and write one report to the journal, which the reporting app shows. It uses no
Claude, downloads no model and starts no trial.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.agents.model_scout import sources
from agent_platform.agents.model_scout.sources import Family, Listed
from agent_platform.agents.news.digest import checked
from agent_platform.agents.web import SiteError

NAME = "model-scout"
REPORT = "model_scout.report"
UK = ZoneInfo("Europe/London")
# The day after the architecture scout's, so they never share the model. launchd uses the same.
RUN_DAY, RUN_HOUR_UK = 2, 10
MOST_MODELS, MOST_TESTS, MOST_LINES = 2, 3, 30


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    publisher: str
    newest_days: int
    most_read: int
    smallest_gb: float
    largest_gb: float
    licences: tuple[str, ...]
    not_for_us: frozenset[str]


@dataclass(frozen=True)
class Candidate:
    model: Listed
    family: Family
    size_gb: float
    about: str  # what its maker says, in the local model's words, or ""


def last_due(now: datetime) -> datetime:
    """The last time a report should have been written."""
    local = now.astimezone(UK)
    at = local.replace(day=RUN_DAY, hour=RUN_HOUR_UK, minute=0, second=0, microsecond=0)
    return at if at <= local else (local.replace(day=1) - timedelta(days=1)).replace(
        day=RUN_DAY, hour=RUN_HOUR_UK, minute=0, second=0, microsecond=0)


def load_config(path: Path) -> Config:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", *Config.__dataclass_fields__} or data["version"] != 1:
        raise ConfigError("model-scout.yaml has the wrong keys or version")
    if not isinstance(data["publisher"], str) or not re.fullmatch(r"[A-Za-z0-9-]{2,40}", data["publisher"]):
        raise ConfigError("publisher must be one name")
    for name, low, high in (("newest_days", 31, 400), ("most_read", 1, 20)):
        if type(data[name]) is not int or not low <= data[name] <= high:
            raise ConfigError(f"{name} must be {low} to {high}")
    if not 0 < data["smallest_gb"] < data["largest_gb"] <= 12:
        raise ConfigError("the sizes must rise, to 12 GB at most")
    for name in ("licences", "not_for_us"):
        if not isinstance(data[name], list) or not data[name] or not all(
                isinstance(x, str) and re.fullmatch(r"[a-z0-9.-]{2,30}", x) for x in data[name]):
            raise ConfigError(f"{name} must be a list of lower-case words")
    return Config(data["publisher"], data["newest_days"], data["most_read"], float(data["smallest_gb"]),
                  float(data["largest_gb"]), tuple(data["licences"]), frozenset(data["not_for_us"]))


def known_models(path: Path) -> tuple[set[str], str]:
    """From the registry (B216): every model already considered, and a line about the one in use on the Mac."""
    models = yaml.safe_load(path.read_text())["models"]
    [using] = [m for m in models if m["runs"] == "mac" and m["status"] == "in use"]
    return {m["weights"].lower() for m in models if m["weights"]}, f"{using['name']}, {using['size_gb']} GB, by {using['maker']}."


@dataclass
class Scout:
    appliance: Appliance
    get: Callable[[str], str]  # one page
    config: Config
    limits: context.Limits
    prompts: Path
    known: set[str]
    using: str
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = lambda line: print(line, flush=True)

    def run(self) -> None:
        now = self.clock()
        due = last_due(now)
        if self.appliance.events(REPORT, due, 1)[0]:
            self.log("already done this month")
            return
        problems: list[str] = []
        candidates, dropped = self.models(now, problems)
        picks = self.pick_models(candidates, now, problems)
        try:
            lines = sources.new_tests(self.get, now - timedelta(days=self.config.newest_days))[:MOST_LINES]
        except SiteError as exc:
            lines = []
            problems.append(str(exc))
        tests = self.pick_tests(lines, now, problems)
        self.appliance.record(REPORT, {
            "candidates": [{"model": c.model.weights, "size_gb": c.size_gb, "licence": c.model.licence,
                            "family": c.family.name, "experimental": c.family.experimental, "about": c.about,
                            "created": c.model.created.date().isoformat(), "downloads": c.model.downloads,
                            "url": f"{sources.HUB}/{c.model.weights}", "picked": c.model.weights in picks,
                            "why": picks.get(c.model.weights, "")} for c in candidates],
            "tests": [{"line": line, "picked": line in tests} for line in lines],
            "dropped": dict(dropped), "problems": [p[:200] for p in problems[:20]]})
        self.log(f"{len(candidates)} models passed the checks, {len(picks)} suggested for a trial, "
                 f"{len(tests)} tests worth a look, {len(problems)} problems")

    # --- what code decides ---------------------------------------------------------------------------

    def models(self, now: datetime, problems: list[str]) -> tuple[list[Candidate], Counter[str]]:
        """Neither list has a substitute, so trouble with either ends the run and it is tried again in an hour."""
        families = sources.families(self.get)
        found, dropped, kept = sources.listed(self.get, self.config.publisher), Counter[str](), []
        for model in found:
            family = sources.family_of(model.weights, families)
            if reason := self._unfit(model, family, now):
                dropped[reason] += 1
            else:
                kept.append((model, family))
        out, seen = [], set()
        for model, family in kept:
            # Several copies of one original: the first listed is the one people use.
            original = model.made_from.lower() or model.weights.lower()
            if original in seen:
                dropped["another copy of the same model"] += 1
                continue
            if len(out) == self.config.most_read:
                dropped["not read, too many this month"] += 1
                continue
            try:
                size = sources.size_gb(self.get, model.weights)
            except SiteError as exc:
                problems.append(str(exc))
                continue
            if size is None or not self.config.smallest_gb <= size <= self.config.largest_gb:
                dropped["the wrong size" if size else "needs a signature"] += 1
                continue
            seen.add(original)
            assert family is not None  # _unfit saw to it
            out.append(Candidate(model, family, size, self.read_card(model, now, problems)))
        return out, dropped

    def _unfit(self, model: Listed, family: Family | None, now: datetime) -> str:
        if model.weights.lower() in self.known:
            return "already in the registry"
        if model.created < now - timedelta(days=self.config.newest_days):
            return "not new"
        if model.licence not in self.config.licences:
            return "the licence"
        if self.config.not_for_us & set(re.split(r"[-_./]", model.weights.split("/", 1)[1].lower())):
            return "made for something else"
        # Billions of numbers, at half a byte each: no need to ask for the size of something far too big.
        billions = [float(n) for n in re.findall(r"(?<![a-z\d.])(\d+(?:\.\d+)?)b(?![a-z\d])", model.weights.lower())]
        if billions and max(billions) / 2 > self.config.largest_gb:
            return "the wrong size"
        return "" if family else "not supported by our model software"

    # --- what the Mac's own model does ---------------------------------------------------------------

    def _ask(self, task: str, blocks: list[Block], question: str, now: datetime) -> str:
        """A new context each time, and no Claude budget."""
        try:
            return Models(NAME, self.appliance, self.limits, 0, self.prompts, record_as="local_call").ask(
                "local", task, blocks, question, now)
        except ModelRefused as exc:
            cause = exc.__cause__
            if isinstance(cause, ApplianceError):  # the kill switch, or no model: stop, and try again later
                raise cause from exc
            raise

    def read_card(self, model: Listed, now: datetime, problems: list[str]) -> str:
        try:
            page = sources.card(self.get, model)
            if len(page) < 80:
                return ""
            answer = self._ask("card", [Block(f"The page about {model.made_from or model.weights}", model.created, page)],
                               "What does its maker say about it?", now)
        except (SiteError, ModelRefused) as exc:
            problems.append(f"{model.weights}: {exc}")
            return ""
        return checked(answer, page)

    def pick_models(self, candidates: list[Candidate], now: datetime, problems: list[str]) -> dict[str, str]:
        """The suggested ones and why. A malformed answer suggests nothing, and the list is still there to read."""
        if not candidates:
            return {}
        ids = {f"M{n}": c for n, c in enumerate(candidates, 1)}
        blocks = [Block("In use now", now, self.using)]
        blocks += [Block(f"{key}: {c.model.weights.split('/', 1)[1]}", c.model.created,
                         f"{c.size_gb} GB. {'Early support in our software. ' if c.family.experimental else ''}"
                         f"{c.about or 'Its maker gave no usable description.'}") for key, c in ids.items()]
        try:
            chosen = _choices(self._ask("models", blocks, "Which are worth a trial? Answer with the JSON object only.", now))
            picks = {}
            for choice in chosen:
                if not isinstance(choice, dict) or set(choice) != {"id", "why"} or choice["id"] not in ids \
                        or not isinstance(choice["why"], str):
                    raise ModelRefused("a choice in the wrong form")
                c = ids[choice["id"]]
                picks[c.model.weights] = checked(choice["why"], f"{self.using} {c.model.weights} {c.size_gb} {c.about}")
            if len(picks) > MOST_MODELS:
                raise ModelRefused(f"more than {MOST_MODELS} choices")
        except ModelRefused as exc:
            problems.append(f"no suggestion: {exc}")
            return {}
        return picks

    def pick_tests(self, lines: list[str], now: datetime, problems: list[str]) -> list[str]:
        if not lines:
            return []
        ids = {f"T{n}": line for n, line in enumerate(lines, 1)}
        half = MOST_LINES // 2  # two blocks at most, each inside the limit for one
        held = list(ids.items())
        blocks = [Block("New tests", now, "\n".join(f"{k}: {v}" for k, v in part)) for part in (held[:half], held[half:]) if part]
        try:
            chosen = _choices(self._ask("tests", blocks, "Which fit our agents? Answer with the JSON object only.", now))
            if len(chosen) > MOST_TESTS or not all(isinstance(c, str) and c in ids for c in chosen):
                raise ModelRefused("choices in the wrong form")
        except ModelRefused as exc:
            problems.append(f"no tests chosen: {exc}")
            return []
        return [ids[c] for c in dict.fromkeys(chosen)]


def _choices(answer: str) -> list[Any]:
    """A malformed answer is refused, never repaired."""
    answer = re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip())
    try:
        data = json.loads(answer)
    except ValueError as exc:
        raise ModelRefused("the answer is not JSON") from exc
    if not isinstance(data, dict) or set(data) != {"choose"} or not isinstance(data["choose"], list):
        raise ModelRefused("the answer has the wrong form")
    return data["choose"]
