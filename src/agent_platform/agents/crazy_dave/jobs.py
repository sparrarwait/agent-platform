"""Crazy Dave's weekly run (decisions B114, B116 and B200 to B203).

Once a week: gather the week's posts and papers, show each one alone to the Mac's own model, keep
the answers that pass the checks in code, and write each idea and one list of them to the journal,
where Grafana shows it. That is all it does: nothing here tests an idea or asks for a test.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError, record_patiently
from agent_platform.agents.crazy_dave import ideas, sources
from agent_platform.agents.crazy_dave.ideas import Idea, Rejected
from agent_platform.agents.crazy_dave.sources import Post
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.agents.web import SiteError

NAME = "crazy-dave"
IDEA, LIST = "crazy_dave.idea", "crazy_dave.list"
UK = ZoneInfo("Europe/London")
# The markets are shut, and it is clear of the Sunday digest. launchd uses the same (crazy-dave.plist.j2).
RUN_DAY, RUN_HOUR_UK = 5, 8  # Saturday, 08:00
WEEK = timedelta(days=7)
TRIES = 3  # posts in a row without an answer before the run gives up
PACE = 1.25  # seconds between events: platformd takes 60 a minute from one agent (B120)
MEMORY = timedelta(days=56)  # how long an idea's link is remembered, so it isn't offered twice
MOST_IDEAS = 20  # in one week: more than that is a list nobody reads


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    most_per_site: int
    forums: tuple[str, ...]
    searches: tuple[str, ...]
    subjects: tuple[str, ...]
    not_companies: frozenset[str]


def last_due(now: datetime) -> datetime:
    """The last time a list should have been written."""
    local = now.astimezone(UK)
    at = (local - timedelta(days=(local.weekday() - RUN_DAY) % 7)).replace(hour=RUN_HOUR_UK, minute=0, second=0, microsecond=0)
    return at if at <= local else at - WEEK


# Each of these goes into an address, so its form is fixed.
_LISTS = {"forums": (r"[a-z0-9-]+\.\d+", 6), "searches": (r"[a-z ]{3,40}", 6), "subjects": (r"q-fin\.[A-Z]{2}", 9),
          "not_companies": (r"[A-Z]{2,6}", 200)}


def load_config(path: Path) -> Config:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", *Config.__dataclass_fields__} or data["version"] != 1:
        raise ConfigError("crazy-dave.yaml has the wrong keys or version")
    if type(data["most_per_site"]) is not int or not 5 <= data["most_per_site"] <= 50:
        raise ConfigError("most_per_site must be 5 to 50")
    for name, (form, most) in _LISTS.items():
        held = data[name]
        # YAML reads some words as true or false, so one may need quotes.
        if not isinstance(held, list) or not 1 <= len(held) <= most or not all(
                isinstance(x, str) and re.fullmatch(form, x) for x in held):
            raise ConfigError(f"{name} must be 1 to {most} entries of the right form")
    return Config(data["most_per_site"], tuple(data["forums"]),
                  tuple(data["searches"]), tuple(data["subjects"]), frozenset(data["not_companies"]))


@dataclass
class Dave:
    appliance: Appliance
    get: Callable[[str], str]  # one page
    config: Config
    limits: context.Limits
    prompts: Path
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = lambda line: print(line, flush=True)
    sleep: Callable[[float], None] = time.sleep
    unanswered: int = 0  # posts in a row the model gave nothing for

    def run(self) -> None:
        now = self.clock()
        due = last_due(now)
        earlier, _ = self.appliance.events(IDEA, now - MEMORY, 200)
        told = {e["payload"].get("url") for e in earlier if datetime.fromisoformat(e["at"]) < due}
        recorded = {e["payload"].get("url") for e in earlier} - told  # by a run that stopped part way
        posts, problems, too_many = self.gather(now, told)
        outcomes = [self.examine(p, now) for p in posts]
        # The same rule may be posted in several places. The first is kept.
        found = list({i.rule.lower(): i for i in reversed(outcomes) if isinstance(i, Idea)}.values())[::-1]
        found.sort(key=lambda i: not i.testable)
        kept, refused = found[:MOST_IDEAS], Counter(o for o in outcomes if isinstance(o, str) and o)
        for idea in kept:
            if idea.url not in recorded:
                self.sleep(PACE)
                record_patiently(self.appliance, IDEA, idea.payload(), self.sleep)
        sites = Counter(p.source for p in posts)
        notes = self._notes(sites, too_many, problems, refused, len(found) - len(kept))
        record_patiently(self.appliance, LIST, {
            "text": ideas.write(now.astimezone(UK), kept, len(posts), notes),
            "read": len(posts), "sites": dict(sites), "ideas": len(kept), "refused": dict(refused),
            "problems": [p[:200] for p in [*too_many, *problems][:20]]}, self.sleep)
        self.log(f"kept {len(kept)} ideas from {len(posts)} posts, {len(problems)} problems")

    @staticmethod
    def _notes(sites: Counter[str], too_many: list[str], problems: list[str], refused: Counter[str], left_out: int) -> list[str]:
        notes = [f"Read: {', '.join(f'{n} from {site}' for site, n in sites.most_common())}."] if sites else []
        if n := refused["about one company"]:
            notes.append(f"{n} thrown out for being about one company.")
        if n := refused[ideas.NOT_QUOTED]:
            notes.append(f"{n} thrown out because the post doesn't say both when to buy and when to sell.")
        if n := refused.total() - refused["about one company"] - refused[ideas.NOT_QUOTED]:
            notes.append(f"{n} left out because the model's answer failed the checks.")
        if left_out:
            notes.append(f"{left_out} more ideas didn't fit in this week's list.")
        notes += [f"{x}." for x in too_many]
        if problems:
            notes.append(f"{len(problems)} thing{'s' * (len(problems) != 1)} couldn't be read, so something may be missing.")
        return notes

    def gather(self, now: datetime, told: set[str]) -> tuple[list[Post], list[str], list[str]]:
        """One site's trouble is noted and the rest carries on. The gateway's refusal stops the run."""
        since, c = now - WEEK, self.config
        asks: list[Callable[[], list[Post]]] = [
            *(lambda f=f: sources.forum(self.get, f, since, now) for f in c.forums),
            lambda: sources.blogs(self.get, since, now),
            *(lambda s=s: sources.hacker_news(self.get, s, since, now) for s in c.searches),
            lambda: sources.papers(self.get, c.subjects, since, now)]
        found: dict[str, Post] = {}
        problems = []
        for ask in asks:
            try:
                for post in ask():
                    found.setdefault(post.url, post)
            except SiteError as exc:
                problems.append(str(exc))
        if len(problems) == len(asks):
            raise RuntimeError("no site could be read")
        posts = sorted((p for p in found.values() if p.url not in told), key=lambda p: p.published, reverse=True)
        kept, count = [], Counter()
        for post in posts:
            count[post.source] += 1
            if count[post.source] <= c.most_per_site:
                kept.append(post)
        too_many = [f"{site}: {n - c.most_per_site} posts left out, too many" for site, n in count.items() if n > c.most_per_site]
        return kept, problems, too_many

    def examine(self, post: Post, now: datetime) -> Idea | str:
        """One post in a context of its own (B115): an idea, "" for none, or why the answer was refused."""
        self.sleep(PACE)
        block = Block(f"{post.title}, from {post.source}", post.published, post.text or "Only the title is known.")
        try:
            # A new `Models` each time, so one post can't affect how the next is read. It has no Claude budget.
            answer = Models(NAME, self.appliance, self.limits, 0, self.prompts, record_as="local_call").ask(
                "local", "find", [block], "Is there a strategy idea in this? Answer with the JSON object only.", now)
        except ModelRefused as exc:
            cause = exc.__cause__
            if isinstance(cause, ApplianceError):
                self.unanswered += 1
                # The kill switch, or no model at all. One post the model can't take is only skipped.
                if cause.status == 403 or self.unanswered == TRIES:
                    raise cause from exc
            return "the model gave no usable answer"
        self.unanswered = 0
        try:
            return ideas.read(answer, post, self.config.not_companies) or ""
        except Rejected as exc:
            return str(exc)
