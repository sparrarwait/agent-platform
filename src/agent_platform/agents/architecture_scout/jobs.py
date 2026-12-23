"""The architecture scout's monthly run (decisions B114, B116 and B210 to B213).

Once a month: work out who matters, following citations one step out from last month's map; gather
what is new; have the Mac's own model match each new thing with a part of the platform; ask Claude
once about the closest few; and write the map and the suggestions to the journal. The Mac turns
those into the page Chris reads. Nothing here changes the platform or asks for a change.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.architecture_scout import advice, people, sources
from agent_platform.agents.architecture_scout.advice import Match, Part, Rejected
from agent_platform.agents.architecture_scout.openalex import OpenAlex
from agent_platform.agents.architecture_scout.people import Field, Person
from agent_platform.agents.architecture_scout.sources import FEEDS, Item
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.agents.news import sources as blogs
from agent_platform.agents.web import SiteError

NAME = "architecture-scout"
PEOPLE, WORKS, REPORT = (f"architecture_scout.{k}" for k in ("people", "works", "report"))
CLAUDE = "claude-sonnet"
UK = ZoneInfo("Europe/London")
RUN_DAY, RUN_HOUR_UK = 1, 10  # the 1st, at 10:00: launchd uses the same (architecture-scout.plist.j2)
MONTH = timedelta(days=31)
MEMORY = timedelta(days=370)  # how long a suggestion is remembered, so it isn't made twice
LOOK_BACK = (timedelta(days=80), timedelta(days=125))  # the map an old ranking is checked against
TRIES, PAUSE = 3, 60.0  # with Claude, and the seconds between
UNANSWERED = 3  # local calls in a row without an answer before the run gives up
MOST_JUDGED = 12
MOST_WORKS = 5  # shown for each person
MOST_BYTES = 28_000  # in one journal event: platformd takes 32,768 with the rest of the request
OWN_BLOGS = {"Simon Willison"}  # feeds that are one person's


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    most_people: int
    most_new_people: int
    most_read: int
    releases: tuple[str, ...]
    parts: dict[str, Part]


def last_due(now: datetime) -> datetime:
    """The last time a report should have been written."""
    local = now.astimezone(UK)
    at = local.replace(day=RUN_DAY, hour=RUN_HOUR_UK, minute=0, second=0, microsecond=0)
    return at if at <= local else (at - timedelta(days=RUN_DAY)).replace(day=RUN_DAY)


def load_config(path: Path) -> Config:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", *Config.__dataclass_fields__} or data["version"] != 1:
        raise ConfigError("architecture-scout.yaml has the wrong keys or version")
    for name, low, high in (("most_people", 20, 200), ("most_new_people", 1, 50), ("most_read", 5, 100)):
        if type(data[name]) is not int or not low <= data[name] <= high:
            raise ConfigError(f"{name} must be {low} to {high}")
    repos, held = data["releases"], data["parts"]
    if not isinstance(repos, list) or len(repos) > 10 or not all(
            isinstance(r, str) and re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", r) and ".." not in r for r in repos):
        raise ConfigError("releases must be up to 10 projects, each as owner/name")
    if not isinstance(held, dict) or set(held) != {area for area, _ in people.AREAS}:
        raise ConfigError("parts must have exactly the areas in people.py")
    parts = {}
    for area, part in held.items():
        if not isinstance(part, dict) or set(part) != set(Part.__dataclass_fields__):
            raise ConfigError(f"{area}: a part has a name, ours, what and decisions")
        if not all(isinstance(part[k], str) and 3 <= len(part[k]) <= 400 for k in ("name", "ours", "what")):
            raise ConfigError(f"{area}: name, ours and what must be 3 to 400 characters")
        if not isinstance(part["decisions"], list) or not part["decisions"] or not all(
                isinstance(d, str) and re.fullmatch(r"B\d+", d) for d in part["decisions"]):
            raise ConfigError(f"{area}: needs at least one decision")
        parts[area] = Part(part["name"], part["ours"], part["what"], tuple(part["decisions"]))
    return Config(data["most_people"], data["most_new_people"], data["most_read"], tuple(repos), parts)


@dataclass
class Scout:
    appliance: Appliance
    get: Callable[[str], str]  # one page
    config: Config
    limits: context.Limits
    claude_budget_usd: float
    prompts: Path
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = lambda line: print(line, flush=True)
    sleep: Callable[[float], None] = time.sleep
    unanswered: int = 0
    unrecorded_usd: list[float] = field(default_factory=list)

    def run(self) -> None:
        now = self.clock()
        today, due = now.date(), last_due(now)
        since = max(today - MONTH, date.min)
        problems: list[str] = []
        before = self.last_map(due)
        alex = OpenAlex(self.get)
        posts = self.posts(since, now, problems)
        chosen, dropped, venues = self.who(alex, posts, before, today, problems)
        told = {s["url"] for e in self._events(REPORT, now - MEMORY, 20) if datetime.fromisoformat(e["at"]) < due
                for s in e["payload"].get("suggestions", [])}
        fresh = self.whats_new(alex, chosen, posts, since, told, problems)
        matches, refused = self.match(fresh, now)
        suggestions, notes = self.judge(matches, now)
        self.write(now, chosen, posts, {
            "run": now.isoformat(), "read": len(fresh), "matched": len(matches), "suggestions": suggestions,
            "joined": sum(p.fresh for p in chosen), "left": dropped[:60], "first": not before,
            "check": self.check(alex, now, problems), "sources": evidence(fresh, matches, suggestions, posts, venues), "notes": notes, "refused": dict(refused),
            "problems": [p[:200] for p in problems[:20]]})
        self.log(f"{len(chosen)} people on the map, {len(fresh)} things read, {len(suggestions)} suggestions, {len(problems)} problems")

    def _events(self, kind: str, since: datetime, limit: int) -> list[dict[str, Any]]:
        return self.appliance.events(kind, since, limit)[0]

    # --- the map ---------------------------------------------------------------------------------------

    def last_map(self, due: datetime) -> list[dict[str, Any]]:
        """The people on the newest map from an earlier month. A run that stopped part way left none."""
        reports = [e for e in self._events(REPORT, due - 3 * MONTH, 10) if datetime.fromisoformat(e["at"]) < due]
        return self._people(reports[-1]["payload"]["run"], due - 3 * MONTH) if reports else []

    def _people(self, run: str, since: datetime) -> list[dict[str, Any]]:
        return [p for e in self._events(PEOPLE, since, 60) if e["payload"]["run"] == run for p in e["payload"]["people"]]

    def who(self, alex: OpenAlex, posts: Sequence[Item], before: Sequence[dict[str, Any]], today: date,
            problems: list[str]) -> tuple[list[Person], list[str], Counter[str]]:
        """Without the citations there is no map worth having, so then the run stops and is tried again."""
        look = Field(alex, today, problems, self.log)
        researchers = self._try(lambda: sources.researchers(self.get), problems)
        talks = self._try(lambda: sources.talks(self.get, today), problems)
        episodes = self._try(lambda: sources.podcasts(self.get, today), problems)
        if not researchers and not before:
            raise RuntimeError("no list of researchers to start from")
        look.start(researchers, talks, episodes, [(p.source, p) for p in posts if p.source in OWN_BLOGS],
                   [(p["n"], p["o"], p["i"]) for p in before])
        try:
            look.widen()
        except SiteError as exc:
            raise RuntimeError(str(exc)) from exc
        chosen = look.choose([p["n"] for p in before], self.config.most_people, self.config.most_new_people)
        totals = self._try(lambda: list(alex.citations(p.id for p in chosen if p.id).items()), problems)
        for p in chosen:
            p.total = dict(totals).get(p.id, 0)
        stayed = {people.key(p.name) for p in chosen}
        return chosen, [p["n"] for p in before if people.key(p["n"]) not in stayed], look.venues

    @staticmethod
    def _try[T](ask: Callable[[], list[T]], problems: list[str]) -> list[T]:
        """One site's trouble is noted and the rest carries on. The gateway's refusal stops the run."""
        try:
            return ask()
        except SiteError as exc:
            problems.append(str(exc))
            return []

    def check(self, alex: OpenAlex, now: datetime, problems: list[str]) -> dict[str, int]:
        """Did the people ranked highly three months ago go on to be cited more than the rest?"""
        old = [e for e in self._events(REPORT, now - LOOK_BACK[1], 10) if datetime.fromisoformat(e["at"]) <= now - LOOK_BACK[0]]
        if not old:
            return {}
        then = [p for p in self._people(old[-1]["payload"]["run"], now - LOOK_BACK[1]) if p["i"] and p["t"]]
        if len(then) < 20:
            return {}
        ranked = sorted(then, key=lambda p: -p["c"])  # by the part of the score this tests
        totals = dict(self._try(lambda: list(alex.citations(p["i"] for p in ranked).items()), problems))
        gained = [100 * (totals[p["i"]] - p["t"]) / p["t"] for p in ranked if p["i"] in totals]
        half = len(gained) // 2
        if not half:
            return {}
        return {"people": len(gained), "top": round(sorted(gained[:half])[half // 2]), "rest": round(sorted(gained[half:])[(len(gained) - half) // 2])}

    # --- what is new --------------------------------------------------------------------------------------

    def posts(self, since: date, now: datetime, problems: list[str]) -> list[Item]:
        found: list[Item] = []
        for source in FEEDS:
            found += self._try(lambda s=source: sources.posts(self.get, s, since, now.date()), problems)
        try:
            theirs, trouble = blogs.langchain(self.get, now - MONTH, now, 230)
            problems += trouble
            found += [Item("Post", i.title, i.url, i.published.date(), sources.cut(i.text), "LangChain") for i in theirs]
        except SiteError as exc:
            problems.append(str(exc))
        for repo in self.config.releases:
            found += self._try(lambda r=repo: sources.releases(self.get, r, since, now.date()), problems)
        return found

    def whats_new(self, alex: OpenAlex, chosen: Sequence[Person], posts: Sequence[Item], since: date, told: set[str],
                  problems: list[str]) -> list[Item]:
        """This month's things, taking turns between papers, talks, posts and releases."""
        groups: dict[str, dict[str, Item]] = {"Paper": {}, "Talk": {}, "Post": {}, "Release": {}}
        for item in [*(w for p in chosen for w in p.works.values()), *posts]:
            if item.kind in groups and item.published >= since and item.url not in told:
                groups[item.kind].setdefault(f"{item.url} {item.title}", item)
        # The best-placed people's papers are first, because `chosen` is in order of score.
        papers = {i.source: i for i in list(groups["Paper"].values())[:self.config.most_read]}
        abstracts = dict(self._try(lambda: list(alex.abstracts(papers).items()), problems))
        groups["Paper"] = {n: replace(i, text=abstracts[n]) for n, i in papers.items() if abstracts.get(n)}
        waiting, kept = [list(g.values()) for g in groups.values()], []
        while any(waiting) and len(kept) < self.config.most_read:
            kept += [w.pop(0) for w in waiting if w]
        return kept[:self.config.most_read]

    # --- the models ---------------------------------------------------------------------------------------

    def _platform(self, now: datetime) -> Block:
        lines = [f"{area}: {p.name}. {p.what}" for area, p in self.config.parts.items()]
        return Block("The parts of the platform", now, "\n".join(lines))

    def match(self, items: Sequence[Item], now: datetime) -> tuple[list[Match], Counter[str]]:
        """Each thing in a context of its own (B115), read by the Mac's own model."""
        found, refused = [], Counter()
        for item in items:
            at = datetime.combine(item.published, datetime.min.time(), UTC)
            blocks = [self._platform(now), Block(f"{item.kind}: {item.title}", at, item.text or "Only the title is known.")]
            try:
                answer = Models(NAME, self.appliance, self.limits, 0, self.prompts, record_as="local_call").ask(
                    "local", "match", blocks, "Which part does it touch? Answer with the JSON object only.", now)
            except ModelRefused as exc:
                cause = exc.__cause__
                if isinstance(cause, ApplianceError):
                    self.unanswered += 1
                    # The kill switch, or no model at all. One thing the model can't take is only skipped.
                    if cause.status == 403 or self.unanswered == UNANSWERED:
                        raise cause from exc
                refused["the model gave no usable answer"] += 1
                continue
            self.unanswered = 0
            try:
                if made := advice.read_match(answer, item, self.config.parts):
                    found.append(made)
            except Rejected as exc:
                refused[str(exc)] += 1
        return found, refused

    def judge(self, matches: Sequence[Match], now: datetime) -> tuple[list[dict[str, str]], list[str]]:
        """One question to Claude about the closest matches, asked again only if it fails."""
        near = advice.shortlist(matches, MOST_JUDGED)
        if not near:
            return [], ["Nothing published this month came close enough to one of our decisions to be worth judging."]
        shown = {f"S{n}": (m, f"{m.item.title} {m.claim} {m.item.text[:1500]}") for n, m in enumerate(near, 1)}
        blocks = [Block(f"{p.name}, decisions {', '.join(p.decisions)}", now, p.what) for p in self.config.parts.values()]
        for number, (m, _) in shown.items():
            at = datetime.combine(m.item.published, datetime.min.time(), UTC)
            text = f"{m.item.title}\nTouches: {self.config.parts[m.part].name}\nIn short: {m.claim}\nIt says: {m.item.text[:1500]}"
            blocks.append(Block(f"{number}, a {m.item.kind.lower()}{f' from {m.item.source}' if m.item.kind != 'Paper' and m.item.source else ''}", at, text))
        for turn in range(1, TRIES + 1):
            try:
                answer = Models(NAME, self.appliance, self.limits, self.claude_budget_usd, self.prompts, self.unrecorded_usd).ask(
                    CLAUDE, "judge", blocks, "Give your verdicts, as the JSON object only.", now)
                kept, dropped = advice.read_verdicts(answer, shown, self.config.parts)
            except ModelRefused as exc:
                cause = exc.__cause__
                if isinstance(cause, ApplianceError) and cause.status == 403:
                    raise cause from exc
                if not isinstance(cause, ApplianceError):
                    break  # over a limit or out of money: asking again won't help
            except Rejected:
                pass
            else:
                notes = [f"{dropped} of Claude's suggestions failed a check and {'was' if dropped == 1 else 'were'} left out."] if dropped else []
                if not any(k["verdict"] in advice.CHANGES for k in kept):
                    notes.insert(0, "Nothing is worth changing this month.")
                return kept, notes
            if turn < TRIES:
                self.sleep(PAUSE)
        return [], ["Claude couldn't be used this month, so nothing was judged. The map is still up to date."]

    # --- the journal ----------------------------------------------------------------------------------------

    def write(self, now: datetime, chosen: Sequence[Person], posts: Sequence[Item], report: dict[str, Any]) -> None:
        """The map in pieces that each fit one event, then the report, which says the map is complete."""
        places: dict[str, int] = {}
        works: list[dict[str, Any]] = []

        def place(item: Item, who: str = "") -> int:
            spot = f"{item.url} {item.title}"
            if spot not in places:
                places[spot] = len(works)
                area = people.area_of(item.title, item.text)
                works.append({"k": item.kind, "t": item.title, "u": item.url, "d": item.published.isoformat(), "a": area,
                              "x": item.text[:200], "o": item.source if item.kind in ("Post", "Release") and item.source not in OWN_BLOGS else "", "p": []})
            if who and who not in works[places[spot]]["p"]:
                works[places[spot]]["p"].append(who)
            return places[spot]

        held = []
        for p in chosen:
            newest = sorted(p.works.values(), key=lambda w: (w.published, w.title), reverse=True)[:MOST_WORKS]
            held.append({"n": p.name, "o": p.org, "i": p.id, "a": [a for a, _ in p.areas.most_common(2)], "s": sorted(p.kinds), "c": p.cited,
                         "t": p.total, "d": p.seen.isoformat(), "sc": p.score, "new": p.fresh, "w": [place(w, p.name) for w in newest],
                         "pt": {k: round(100 * v) for k, v in people.parts(p, now.date()).items()}})
        for post in posts:
            place(post)
        run = report["run"]
        for kind, name, rows in ((PEOPLE, "people", held), (WORKS, "works", works)):
            for group in pieces(rows):
                self.appliance.record(kind, {"run": run, name: group})
        self.appliance.record(REPORT, {**report, "people": len(held), "works": len(works)})


def evidence(fresh: Sequence[Item], matches: Sequence[Match], suggestions: Sequence[dict[str, str]], posts: Sequence[Item],
             venues: Counter[str]) -> dict[str, dict[str, Any]]:
    """What the review of our sources needs (B214): what each one gave us, and where they point that we don't look."""
    named = {(s["url"], s["source"]) for s in suggestions if s["verdict"] in advice.CHANGES}
    gave = {origin(i): [0, 0, 0] for i in fresh}
    for item in fresh:
        gave[origin(item)][0] += 1
        gave[origin(item)][2] += (item.url, item.title) in named
    for m in matches:
        gave[origin(m.item)][1] += m.strong
    return {"gave": gave, "links": dict(Counter(n for p in posts for n in p.links).most_common(40)), "venues": dict(venues.most_common(20))}


def origin(item: Item) -> str:
    return {"Paper": "OpenAlex", "Talk": "AI Engineer", "Release": "GitHub"}.get(item.kind, item.source)


def pieces(rows: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """In order, each small enough for one journal event."""
    groups: list[list[dict[str, Any]]] = [[]]
    size = 0
    for row in rows:
        length = len(json.dumps(row)) + 2
        if groups[-1] and size + length > MOST_BYTES:
            groups.append([])
            size = 0
        groups[-1].append(row)
        size += length
    return groups
