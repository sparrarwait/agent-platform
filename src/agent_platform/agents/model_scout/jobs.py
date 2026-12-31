"""The model scout's map, report and research, once a month (decisions B218, B423, B424 and B426).

Once a month code maps the local model field and sorts it into four groups (field.py), with no model asked.
The Mac's own model then reads the pages of the untried models that might fit, each alone, and
suggests at most two for a trial, and one subject is looked into properly (research.py). All of it goes to
the journal; the Mac makes a page of the map and the research, and the reporting app shows the report. Only
the research asks Claude, once. It downloads no model and starts no trial.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field as slot
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from agent_platform import context
from agent_platform.agents import reading
from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.agents.model_scout import field, research, sources, survey
from agent_platform.agents.model_scout.field import Copy, Original, Rules
from agent_platform.agents.model_scout.sources import Family
from agent_platform.agents.reading import checked, unfence
from agent_platform.agents.web import SiteError

NAME = "model-scout"
REPORT, RESEARCH, SURVEY = "model_scout.report", "model_scout.research", "model_scout.survey"
CLAUDE = "claude-sonnet"
MEMORY = timedelta(days=1100)  # of the subjects already looked into
ROWS, MAP = "model_scout.field", "model_scout.map"  # the models, in pieces, then the event that says the map is whole
# The day after the architecture scout's, so they never share the model. launchd uses the same.
RUN_DAY, RUN_HOUR_UK = 2, 10
MOST_MODELS, MOST_TESTS, MOST_LINES = 2, 3, 30


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    newest_days: int
    most_read: int
    licences: tuple[str, ...]
    not_for_us: frozenset[str]
    rules: Rules
    survey_live: bool
    survey_most: int
    research: research.Settings


@dataclass(frozen=True)
class Known:
    """A model on the Mac that the registry already has (B216)."""

    id: str
    weights: str
    source: str


@dataclass(frozen=True)
class Candidate:
    original: Original
    copy: Copy
    family: Family | None
    about: str  # what its maker says, in the local model's words, or ""


@dataclass(frozen=True)
class Found:
    """One model on the map."""

    original: Original
    copies: tuple[Copy, ...]
    family: Family | None
    group: str
    row: dict[str, Any]


def last_due(now: datetime) -> datetime:
    """The last time a report should have been written."""
    return reading.monthly(now, RUN_DAY, RUN_HOUR_UK)


def load_config(path: Path) -> Config:
    data = reading.settings(path, ("newest_days", "most_read", "licences", "not_for_us", "map", "survey", "research"), "model-scout.yaml", ConfigError)
    for name, low, high in (("newest_days", 31, 400), ("most_read", 1, 20)):
        if type(data[name]) is not int or not low <= data[name] <= high:
            raise ConfigError(f"{name} must be {low} to {high}")
    for name in ("licences", "not_for_us"):
        if not isinstance(data[name], list) or not data[name] or not all(
                isinstance(x, str) and re.fullmatch(r"[a-z0-9.-]{2,30}", x) for x in data[name]):
            raise ConfigError(f"{name} must be a list of lower-case words")
    look = data["survey"]
    if not isinstance(look, dict) or set(look) != {"live", "most_read"} or type(look["live"]) is not bool \
            or type(look["most_read"]) is not int or not 1 <= look["most_read"] <= 100:
        raise ConfigError("survey needs live, and most_read of 1 to 100")
    held = data["map"]
    if not isinstance(held, dict) or set(held) != set(Rules.__dataclass_fields__):
        raise ConfigError("map has the wrong keys")
    lists = {k: v for k, v in held.items() if isinstance(v, list)}
    if set(lists) != {"follow", "gguf_families", "gguf_not", "gguf_types"} or not all(isinstance(x, str) and x for v in lists.values() for x in v):
        raise ConfigError("follow and the gguf settings must be lists of names")
    if not isinstance(held["cannot_use"], dict) or not all(isinstance(x, str) and x for kv in held["cannot_use"].items() for x in kv):
        raise ConfigError("cannot_use must give a reason for each copy")
    numbers = [held[k] for k in ("fits_gb", "tight_gb", "near_gb", "fewest_bits", "normal_bits", "smallest_billions")]
    if not all(type(n) in (int, float) and n > 0 for n in numbers) or not held["fits_gb"] <= held["tight_gb"] <= held["near_gb"] <= 32:
        raise ConfigError("the sizes must rise, to 32 GB at most")
    if type(held["most_models"]) is not int or not 10 <= held["most_models"] <= 150:
        raise ConfigError("most_models must be 10 to 150")
    return Config(data["newest_days"], data["most_read"], tuple(data["licences"]), frozenset(data["not_for_us"]),
                  Rules(**{k: tuple(v) if isinstance(v, list) else v for k, v in held.items()}), look["live"], look["most_read"], research.settings(data["research"], ConfigError))


def known_models(path: Path) -> tuple[list[Known], str]:
    """From the registry (B216): every Mac model already considered, and a line about the one in use."""
    models = [m for m in yaml.safe_load(path.read_text())["models"] if m["runs"] == "mac"]
    [using] = [m for m in models if m["status"] == "in use"]
    return [Known(m["id"], m["weights"] or "", m["source"]) for m in models], f"{using['name']}, {using['size_gb']} GB, by {using['maker']}."


def finished(report: Mapping[str, Any], listing: bool) -> bool:
    """A report from before the lists were switched on doesn't end the month, so they are made at the next install."""
    return not listing or report.get("lists") is True


@dataclass
class Scout:
    appliance: Appliance
    get: Callable[[str], str]  # one page
    config: Config
    limits: context.Limits
    prompts: Path
    known: Sequence[Known]
    using: str
    claude_budget_usd: float = 0
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = lambda line: print(line, flush=True)
    unrecorded_usd: list[float] = slot(default_factory=list)

    def run(self) -> None:
        now = self.clock()
        if any(finished(e["payload"], self.config.survey_live) for e in self.appliance.events(REPORT, last_due(now), 20)[0]):
            self.log("already done this month")
            return
        found = self.map(now)
        if self.config.survey_live:
            self.survey(found, now)
        if self.config.research.live and not self.appliance.events(RESEARCH, last_due(now), 1)[0]:
            self.look_into(found, now)
        self.report(found, now)  # last, because the Mac takes it to mean that the month's work is done

    # --- the map, by code alone -----------------------------------------------------------

    def map(self, now: datetime) -> list[Found]:
        """Trouble with a list ends the run, and it is tried again in an hour. Trouble with one model leaves only that one out."""
        problems: list[str] = []
        before = self._last_map(now)
        families = sources.families(self.get)
        entries = {e["id"]: e for e in field.popular(self.get)}
        follow = field.followed(self.get, self.config.rules.follow)
        seeds = self._seeds(problems)
        unread: list[str] = []
        read: list[tuple[Original, list[dict[str, Any]], tuple[Copy, ...], Family | None, bool]] = []
        for name in dict.fromkeys([*seeds, *entries, *follow, *before]):
            if len(read) == self.config.rules.most_models:
                break
            if f"{name}-it" in entries or f"{name}-Instruct" in entries:
                continue  # the one tuned to follow instructions is the one to try
            try:
                one = field.original(entries.get(name) or field.one(self.get, name))
                if one is None or not self._wanted(one, now, name in seeds):
                    continue
                made = {e["id"]: e for e in [*follow.get(name, []), *field.copies_of(self.get, name)]}
                if name not in seeds and len({n.split("/")[0] for n in made}) < field.JOIN:
                    continue
                family, by_base = sources.family_of(name, families), False
                if not family and one.base:
                    family = sources.family_of(one.base, families)
                    by_base = family is not None
                sizes = [field.sized(self.get, e, family, self.config.rules, one.billions)
                         for e in field.worth_sizing(list(made.values()), self.config.rules.follow, one.billions, self.config.rules)]
            except SiteError as exc:
                unread.append(name)
                problems.append(str(exc))
                continue
            read.append((one, list(made.values()), tuple(c for c in sizes if c), family, by_base))
        if len(unread) > max(3, len(read) // 5):
            raise SiteError(f"huggingface.co: {len(unread)} models could not be read, so there is no map")
        for name, ids in list(seeds.items()):  # some copies don't say what they were made from
            for one, *_ in read:
                if one.name != name and one.name.split("/")[1].lower() == field.plain(name):
                    seeds[one.name] = [*seeds.get(one.name, []), *ids]
        found = [self._sorted(r, read, seeds) for r in read]
        groups = {f.original.name: f.group for f in found}
        run = now.isoformat()
        for group in reading.pieces([f.row for f in found]):
            self.appliance.record(ROWS, {"run": run, "models": group})
        changed = field.moves(before, groups, unread) if before else {"joined": [], "left": [], "moved": []}
        self.appliance.record(MAP, {"run": run, "count": len(found), "groups": groups, "first": not before,
                                    **{k: v[:40] for k, v in changed.items()}, "problems": [p[:200] for p in problems[:20]]})
        self.log(f"{len(found)} models on the map, {len(changed['moved'])} moved, {len(changed['joined'])} joined, "
                 f"{len(changed['left'])} left, {len(problems)} problems")
        return found

    def _last_map(self, now: datetime) -> dict[str, str]:
        """Last month's groups, not an earlier try from this month, so that a second run still shows what moved."""
        due = last_due(now)
        held = [e for e in self.appliance.events(MAP, now - field.YEAR, 50)[0] if datetime.fromisoformat(e["payload"]["run"]) < due]
        return max(held, key=lambda e: e["payload"]["run"])["payload"]["groups"] if held else {}

    def _seeds(self, problems: list[str]) -> dict[str, list[str]]:
        """The originals of the models in the registry, each with its registry ids."""
        seeds: dict[str, list[str]] = {}
        for known in self.known:
            name = known.weights
            if not name:
                link = re.fullmatch(rf"{re.escape(sources.HUB)}/({sources.REPO.pattern})", known.source)
                name = link[1] if link else ""
            if not name:
                continue
            try:
                entry = field.one(self.get, name)
            except SiteError as exc:
                problems.append(str(exc))
                continue
            seeds.setdefault(field.made_from(entry) or name, []).append(known.id)
        return seeds

    def _wanted(self, one: Original, now: datetime, seed: bool) -> bool:
        words = set(re.split(r"[-_./]", one.name.split("/", 1)[1].lower()))
        return seed or (one.created >= now - field.YEAR and one.billions >= self.config.rules.smallest_billions
                        and not self.config.not_for_us & words)

    def _sorted(self, read: tuple[Original, list[dict[str, Any]], tuple[Copy, ...], Family | None, bool],
                everything: Sequence[tuple[Original, list[dict[str, Any]], tuple[Copy, ...], Family | None, bool]],
                seeds: dict[str, list[str]]) -> Found:
        one, made, copies, family, by_base = read
        # A model tuned from another of the same size can be squeezed the same way.
        sibling = min((c.size_gb for o, _, held, _, _ in everything if o.name == one.base and abs(o.billions - one.billions) < 1
                       for c in held), default=None)
        verdict = field.sort_into(one.billions, copies, family, by_base, self.config.rules, sibling)
        return Found(one, copies, family, verdict[0], field.row(one, copies, made, family, verdict, seeds.get(one.name, [])))

    # --- the report -----------------------------------------------------------------------

    def report(self, found: Sequence[Found], now: datetime) -> None:
        problems: list[str] = []
        candidates, dropped = self.models(found, now, problems)
        picks = self.pick_models(candidates, now, problems)
        try:
            lines = sources.new_tests(self.get, now - timedelta(days=self.config.newest_days))[:MOST_LINES]
        except SiteError as exc:
            lines = []
            problems.append(str(exc))
        tests = self.pick_tests(lines, now, problems)
        self.appliance.record(REPORT, {
            "candidates": [{"model": c.copy.name, "size_gb": c.copy.size_gb, "licence": c.original.licence,
                            "family": c.family.name if c.family else "", "experimental": not c.family or c.family.experimental, "about": c.about,
                            "created": c.original.created.date().isoformat(), "downloads": c.original.downloads,
                            "url": f"{sources.HUB}/{c.copy.name}", "picked": c.copy.name in picks,
                            "why": picks.get(c.copy.name, "")} for c in candidates],
            "tests": [{"line": line, "picked": line in tests} for line in lines],
            "lists": self.config.survey_live, "dropped": dict(dropped), "problems": [p[:200] for p in problems[:20]]})
        self.log(f"{len(candidates)} models passed the checks, {len(picks)} suggested for a trial, "
                 f"{len(tests)} tests worth a look, {len(problems)} problems")

    def models(self, found: Sequence[Found], now: datetime, problems: list[str]) -> tuple[list[Candidate], Counter[str]]:
        """The models on the map worth reading about, and how many were passed over and why."""
        out: list[Candidate] = []
        dropped: Counter[str] = Counter()
        for f in found:
            if reason := self._unfit(f, now) or ("not read, too many this month" if len(out) == self.config.most_read else ""):
                dropped[reason] += 1
                continue
            copy = min((c for c in f.copies if not c.trouble), key=lambda c: (abs((c.bits or 0) - self.config.rules.normal_bits)
                       if c.size_gb <= self.config.rules.fits_gb else 99, c.size_gb))
            out.append(Candidate(f.original, copy, f.family, self.read_card(f.original, now, problems)))
        return out, dropped

    def _unfit(self, f: Found, now: datetime) -> str:
        if f.row["reg"]:
            return "already in the registry"
        if f.group not in (field.SHOULD, field.MIGHT):
            return "too big today"
        if not f.family:
            return "not supported by our model software"
        if f.original.licence not in self.config.licences:
            return "the licence"
        return "not new" if f.original.created < now - timedelta(days=self.config.newest_days) else ""

    # --- every model read about, and put on a list ------------------------------------------------------

    def survey(self, found: Sequence[Found], now: datetime) -> None:
        """Pages read in the last half year aren't read again, so the first run is long and the rest are short.
        What is read is written in tens, so a run that stops part way isn't wasted."""
        held = {m["n"]: m for e in self.appliance.events(SURVEY, now - survey.AGAIN, 200)[0] for m in e["payload"]["models"]
                if m["use"] and datetime.fromisoformat(m["at"]) > now - survey.AGAIN}
        lists, waiting, done, problems = self.config.licences, [], [], 0
        reads = 0

        def write() -> None:
            if waiting:
                self.appliance.record(SURVEY, {"run": now.isoformat(), "models": list(waiting)})
                done.extend(waiting)
                waiting.clear()

        # What fits today is read first, then the biggest: if there are too many, the least useful wait a month.
        order = {field.SHOULD: 0, field.MIGHT: 1, field.RESIZE: 2, field.NEVER: 3}
        for f in sorted(found, key=lambda f: (order[f.group], -f.original.billions)):
            name, got = f.original.name, None
            if name in held:
                waiting.append(survey.again(held[name], f.row, lists))
            else:
                if survey.place(f.row, "", lists)[0] != survey.DISCOUNT and reads < self.config.survey_most:
                    reads += 1
                    try:
                        text = research.telling(self.get(f"{sources.HUB}/{name}/raw/main/README.md"))
                        got = survey.take(self._ask, research.Source("Model page", name, f"{sources.HUB}/{name}", f.original.created, text), now)
                    except (SiteError, ModelRefused, research.Rejected):
                        problems += 1
                waiting.append(survey.entry(f.row, got, now, lists))
            if len(waiting) == 10:
                write()
        write()
        count = Counter(m["l"] for m in done)
        self.log(f"{reads} pages read: {count[survey.TEST]} models to test now, {count[survey.COMPRESS]} to compress first, "
                 f"{count[survey.DISCOUNT]} discounted, {problems} pages not understood")

    # --- and the research --------------------------------------------------------------------------------

    def look_into(self, found: Sequence[Found], now: datetime) -> None:
        """One subject. A subject counts as done only once Claude has answered, so a failure is looked at again next month."""
        rows, settings, problems = [f.row for f in found], self.config.research, []
        done = {e["payload"]["subject"]: datetime.fromisoformat(e["at"]) for e in self.appliance.events(RESEARCH, now - MEMORY, 50)[0]
                if e["payload"]["answer"]}
        changed = {n for e in self.appliance.events(MAP, now - timedelta(days=31), 10)[0]
                   for n in [*e["payload"]["joined"], *(m[0] for m in e["payload"]["moved"])]}
        subject = research.choose(settings.asked, settings.methods, done, rows, changed, now)
        if subject is None:
            self.log("no subject is worth looking into this month")
            return
        read = research.gather(self.get, subject, settings.methods, rows, settings.most_read, problems)
        notes: dict[str, research.Note] = {}
        for source in read:
            try:
                note = research.take_note(self._ask, subject.question, source, now)
            except (ModelRefused, research.Rejected) as exc:
                problems.append(f"{source.title[:60]}: {exc}")
                continue
            if note:
                notes[f"N{len(notes) + 1}"] = note
        made, dropped = self.judge(subject, notes, rows, now, problems)
        self.appliance.record(RESEARCH, {
            "run": now.isoformat(), "subject": subject.id, "question": subject.question, "read": len(read), **made, "dropped": dropped,
            "sources": [research.told(n, note) for n, note in notes.items()], "problems": [p[:200] for p in problems[:20]]})
        self.log(f"looked into {subject.id}: {len(read)} sources read, {len(made['verdicts'])} verdicts, {len(problems)} problems")

    def judge(self, subject: research.Subject, notes: dict[str, research.Note], rows: Sequence[dict[str, Any]], now: datetime,
              problems: list[str]) -> tuple[dict[str, Any], int]:
        """One question to Claude. A refused answer isn't asked for again: the sources are still there to read."""
        nothing: dict[str, Any] = {"answer": "", "unknown": "", "verdicts": []}
        if not notes:
            problems.append("nothing usable was found")
            return nothing, 0
        rules = self.config.rules
        near = [r for r in rows if r["g"] in (field.MIGHT, field.RESIZE) and (not subject.method or subject.method in r["ms"])][:15]
        blocks = [Block("This Mac", now, f"In use now: {self.using} The model may use 12 GB in all. A download of up to {rules.fits_gb:g} GB "
                        f"leaves room to work in, and {rules.tight_gb:g} GB is a tight fit."),
                  Block("Models on the map that this could help", now, "\n".join(
                      f"{r['n'].split('/')[1]}, {r['b']} billion weights: {r['why']}" for r in near) or "None."),
                  *(Block(f"{n}, {note.source.kind.lower()}", note.source.at, research.line(note)) for n, note in notes.items())]
        try:
            answer = Models(NAME, self.appliance, self.limits, self.claude_budget_usd, self.prompts, self.unrecorded_usd).ask(
                CLAUDE, "judge", blocks, f"The question: {subject.question} Answer with the JSON object only.", now)
            return research.read_verdict(answer, notes, " ".join([subject.question, *(b.text for b in blocks)]))
        except ModelRefused as exc:
            reading.stop_if_refused(exc)
            problems.append(f"Claude wasn't used: {exc}")
        except research.Rejected as exc:
            problems.append(f"Claude's answer was refused: {exc}")
        return nothing, 0

    # --- what the Mac's own model does ---------------------------------------------------------------

    def _ask(self, task: str, blocks: list[Block], question: str, now: datetime) -> str:
        """A new context each time, and no Claude budget. Unlike the other agents, one lost call ends the run:
        it makes only a dozen or so, and the Mac tries again in an hour."""
        try:
            return reading.ask_local(NAME, self.appliance, self.limits, self.prompts, task, blocks, question, now)
        except ModelRefused as exc:
            cause = exc.__cause__
            if isinstance(cause, ApplianceError):  # the kill switch, or no model: stop, and try again later
                raise cause from exc
            raise

    def read_card(self, model: Original, now: datetime, problems: list[str]) -> str:
        try:
            page = sources.card(self.get, model.name)
            if len(page) < 80:
                return ""
            answer = self._ask("card", [Block(f"The page about {model.name}", model.created, page)],
                               "What does its maker say about it?", now)
        except (SiteError, ModelRefused) as exc:
            problems.append(f"{model.name}: {exc}")
            return ""
        return checked(answer, page)

    def pick_models(self, candidates: list[Candidate], now: datetime, problems: list[str]) -> dict[str, str]:
        """The suggested ones and why. A malformed answer suggests nothing, and the list is still there to read."""
        if not candidates:
            return {}
        ids = {f"M{n}": c for n, c in enumerate(candidates, 1)}
        blocks = [Block("In use now", now, self.using)]
        blocks += [Block(f"{key}: {c.copy.name.split('/', 1)[1]}", c.original.created,
                         f"{c.copy.size_gb} GB. {'Early support in our software. ' if not c.family or c.family.experimental else ''}"
                         f"{c.about or 'Its maker gave no usable description.'}") for key, c in ids.items()]
        try:
            chosen = _choices(self._ask("models", blocks, "Which are worth a trial? Answer with the JSON object only.", now))
            picks = {}
            for choice in chosen:
                if not isinstance(choice, dict) or set(choice) != {"id", "why"} or choice["id"] not in ids \
                        or not isinstance(choice["why"], str):
                    raise ModelRefused("a choice in the wrong form")
                c = ids[choice["id"]]
                picks[c.copy.name] = checked(choice["why"], f"{self.using} {c.copy.name} {c.copy.size_gb} {c.about}")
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
    try:
        data = json.loads(unfence(answer))
    except ValueError as exc:
        raise ModelRefused("the answer is not JSON") from exc
    if not isinstance(data, dict) or set(data) != {"choose"} or not isinstance(data["choose"], list):
        raise ModelRefused("the answer has the wrong form")
    return data["choose"]
