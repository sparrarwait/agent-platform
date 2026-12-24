"""The news agent's weekly run (decisions B114 to B117, B167 to B169).

Once a week: gather the week's articles, papers, podcasts and world events; have the Mac's own
model sum up each article in a context of its own; ask Claude once which to choose; have the
Mac's model write a sentence about each choice; check every sentence; and write the digest to the
journal, where Grafana shows it. If Claude can't be used, the digest says so and lists the newest
articles instead.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.agents.news import digest, sources
from agent_platform.agents.news.sources import Event, Item
from agent_platform.agents.web import SiteError

UK = ZoneInfo("Europe/London")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEK = timedelta(days=7)
RETRY = timedelta(minutes=30)
TRIES = 3  # with Claude, for one digest
MAX_ITEMS, MAX_EVENTS = 40, 160
FIRST_TRY = 6_000  # characters, near the 1,500 tokens one block may have (B116)
EVENTS_TRY = 3_500  # the same for world events, whose names and IDs take more tokens
DIGEST = "news.digest"
STORIES = "news.stories"  # the same digest story by story, for the page where Chris rates it (B241)
OTHER = "something else"
CLAUDE = "claude-sonnet"
NO_CLAUDE = "Claude: "  # starts the problem that says why Claude didn't choose


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    run_day: str
    run_hour_uk: int
    most_minutes: int
    words_a_minute: int
    paper_minutes: int
    langchain: dict[str, int]
    reader: str
    shares: dict[str, str]
    subjects: tuple[str, ...]


def load_config(path: Path) -> Config:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"version", *Config.__dataclass_fields__} or data["version"] != 1:
        raise ConfigError("news.yaml has the wrong keys or version")
    for name, low, high in (("run_hour_uk", 0, 23), ("most_minutes", 30, 300), ("words_a_minute", 100, 500),
                            ("paper_minutes", 5, 120)):
        if type(data[name]) is not int or not low <= data[name] <= high:
            raise ConfigError(f"{name} must be {low} to {high}")
    if data["run_day"] not in DAYS:
        raise ConfigError("run_day must be a day of the week")
    if not isinstance(data["reader"], str) or not 20 <= len(data["reader"]) <= 1500:
        raise ConfigError("reader must be 20 to 1500 characters")
    share = data["langchain"]
    if not isinstance(share, dict) or set(share) != {"read", "aware"} or not all(
            type(n) is int and 0 <= n <= digest.MOST[name] for name, n in share.items()):
        raise ConfigError("langchain must say how many to read and how many to be aware of")
    held = data["shares"]
    # YAML reads some words as true or false, so a symbol may need quotes.
    if not isinstance(held, dict) or len(held) > 5 or not all(
            isinstance(k, str) and re.fullmatch(r"[A-Z]{1,5}", k) and isinstance(v, str) and v for k, v in held.items()):
        raise ConfigError("shares must be up to 5 symbols, each with a name")
    subjects = data["subjects"]
    if not isinstance(subjects, list) or not 2 <= len(subjects) <= 20 or len(set(subjects)) != len(subjects) or not all(
            isinstance(s, str) and re.fullmatch(r"[a-z][a-z ]{2,30}", s) for s in subjects) or OTHER in subjects:
        raise ConfigError("subjects must be 2 to 20 different subjects in small letters")
    return Config(**{k: v for k, v in data.items() if k not in ("version", "subjects")}, subjects=tuple(subjects))


@dataclass
class News:
    appliance: Appliance
    get: Callable[[str], str]  # one page
    config: Config
    limits: context.Limits
    claude_budget_usd: float
    prompts: Path
    prices: Path
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = lambda line: print(line, flush=True)
    sleep: Callable[[float], None] = time.sleep
    done: datetime | None = None
    not_before: datetime = field(default=datetime.min.replace(tzinfo=UTC))
    chooser: str = CLAUDE  # the model that chooses. The local one only sits the test for it (B217)
    tries: int = 0  # with Claude, for the digest that is due
    summaries: dict[str, str] = field(default_factory=dict)  # kept between tries, so nothing is read twice
    unrecorded_usd: list[float] = field(default_factory=list)

    def due(self, now: datetime) -> datetime:
        """The last time a digest should have been written."""
        local = now.astimezone(UK)
        back = (local.weekday() - DAYS.index(self.config.run_day)) % 7
        at = (local - timedelta(days=back)).replace(hour=self.config.run_hour_uk, minute=0, second=0, microsecond=0)
        return at if at <= local else at - WEEK

    def tick(self) -> None:
        now = self.clock()
        due = self.due(now)
        if self.done == due or now < self.not_before:
            return
        written, _ = self.appliance.events(DIGEST, due, TRIES)  # also across restarts
        # After a restart, a digest that had to do without Claude is written again, a few times at most.
        if len(written) < TRIES and all(_without_claude(e) for e in written):
            self.not_before = now + RETRY  # holds only if the run stops part way
            self.run(now, due)
            self.not_before = datetime.min.replace(tzinfo=UTC)
        self.done, self.tries = due, 0
        self.summaries.clear()

    def run(self, now: datetime, due: datetime) -> None:
        items, events, problems = self.gather(now)
        shown = {key: self.describe(item, now) for key, item in items.items()}
        shown |= {key: event_line(key, event) for key, event in events.items()}
        tried, _ = self.appliance.events("news.model_call", due, 200)
        # Answers it gave are in the journal, also from before a restart; refused calls are not.
        self.tries = max(self.tries, sum(e["payload"].get("task") == "pick" for e in tried))
        notes, picks = [], None
        if self.tries < TRIES:
            self.tries += 1
            try:
                picks = self.ask_chooser(items, events, shown, now)
            except ModelRefused as exc:
                self._stop_if_refused(exc)
                if self.tries < TRIES and not isinstance(exc.__cause__, context.ContextBudgetError):
                    raise  # tick tries again in half an hour
                problems.append(f"{NO_CLAUDE}{exc}")
        else:
            problems.append(f"{NO_CLAUDE}no tries left")
        if picks is None:
            picks = digest.without_claude(items, self.config.most_minutes, self.config.langchain)
            notes.append("Claude couldn't be used this week, so these are simply the newest articles, and world news is missing.")
        if unread := sum(not p.startswith(NO_CLAUDE) for p in problems):
            notes.append(f"{unread} thing{'s' * (unread != 1)} couldn't be read, so something may be missing.")
        page = self.comment(picks, items, events, shown, now)
        prices = digest.shares(self.prices, self.config.shares, now)
        text = digest.write(now.astimezone(UK), page, prices, notes)
        self.appliance.record(DIGEST, {
            "run": now.isoformat(), "text": text, "minutes": sum(i.minutes for i, _ in page.read),
            "read": [i.url for i, _ in page.read], "listen": [i.url for i, _ in page.listen],
            "items": len(items), "events": len(events), "dropped": [d[:120] for d in picks.dropped[:20]],
            "problems": [p[:200] for p in problems[:20]]})
        self._record_stories(page, prices, notes, now)
        self.log(f"wrote the digest from {len(items)} items and {len(events)} events, {len(problems)} problems")

    def _record_stories(self, page: digest.Page, prices: list[str], notes: list[str], now: datetime) -> None:
        """An event of its own: with the text as well, one could be too long for the journal. The digest stands without it."""
        subjects = {item.url: self.subject(item, now) for item, _ in (*page.read, *page.listen, *page.aware)}
        try:
            self.appliance.record(STORIES, {"run": now.isoformat(), "week": page.week, "prices": prices, "notes": notes,
                                            "stories": digest.stories(page, subjects)})
        except ApplianceError as exc:
            self.log(f"the digest is written, but not its stories for the ratings page: {exc}")

    # --- gathering ---------------------------------------------------------------------------------

    def gather(self, now: datetime) -> tuple[dict[str, Item], dict[str, Event], list[str]]:
        """One site's trouble is noted and the rest carries on. The gateway's refusal stops the run."""
        since, words, problems = now - WEEK, self.config.words_a_minute, []
        found: list[Item] = []
        events: list[Event] = []
        linked: dict[str, datetime] = {}
        try:
            posts, linked = sources.latent_space(self.get, since, now, words)
            found += posts
        except SiteError as exc:
            problems.append(str(exc))
        try:
            posts, trouble = sources.langchain(self.get, since, now, words)
            found, problems = found + posts, problems + trouble
        except SiteError as exc:
            problems.append(str(exc))
        try:
            found += sources.papers(self.get, linked, self.config.paper_minutes)
        except SiteError as exc:
            problems.append(str(exc))
        events, trouble = sources.world_events(self.get, since, now, self.sleep)
        problems += trouble
        if not found and not events:
            raise RuntimeError("no site could be read")
        earlier, _ = self.appliance.events(DIGEST, now - 6 * WEEK, 10)
        told = {url for e in earlier if not _without_claude(e) for name in ("read", "listen") for url in e["payload"].get(name, [])}
        fresh = [i for i in {i.url: i for i in found}.values() if i.url not in told]
        fresh.sort(key=lambda i: (i.kind == "paper", -i.published.timestamp()))  # papers go first if there are too many
        for name, held, most in (("articles", fresh, MAX_ITEMS), ("events", events, MAX_EVENTS)):
            if len(held) > most:
                problems.append(f"{len(held) - most} {name} left out: too many")
        return ({f"A{n}": i for n, i in enumerate(fresh[:MAX_ITEMS], 1)},
                {f"E{n}": e for n, e in enumerate(events[-MAX_EVENTS:], 1)}, problems)

    # --- the models --------------------------------------------------------------------------------

    def describe(self, item: Item, now: datetime) -> str:
        """What Claude is shown about one item: the local model's summary, or the site's own words."""
        if item.text and item.url not in self.summaries:
            source = f"{item.title} {item.blurb} {item.text}"
            self.summaries[item.url] = self.write_locally("summary", lambda: [self._fit(item)], "Sum up this article.", source, now)
        return f"{item.title}\n{item.kind}, {item.source}, {item.minutes} minutes\n{self._about(item)}"

    def _about(self, item: Item) -> str:
        return self.summaries.get(item.url) or item.blurb or item.text[:600]

    def write_locally(self, task: str, blocks: Callable[[], list[Block]], question: str, source: str, now: datetime) -> str:
        """A checked sentence or two from the Mac's own model, or nothing."""
        try:
            # A new `Models` each time: one subject, one clean context (B115). Its calls are free,
            # so they are kept apart from the ones that count towards the budget.
            answer = Models("news", self.appliance, self.limits, 0, self.prompts, record_as="local_call").ask(
                "local", task, blocks(), question, now)
        except ModelRefused as exc:
            self._stop_if_refused(exc)
            return ""
        return digest.checked(answer, source)

    def comment(self, picks: digest.Picks, items: dict[str, Item], events: dict[str, Event], shown: dict[str, str],
                now: datetime) -> digest.Page:
        """The sentence beside each choice. Where the model's can't be used, the source's own words are."""
        page = digest.Page()
        for keys, kept in ((picks.read, page.read), (picks.listen, page.listen)):
            for key in keys:
                why = self.say_why(Block("The choice", items[key].published, shown[key]), now)
                kept.append((items[key], why or self._about(items[key])))
        page.aware = [(items[key], self._about(items[key])) for key in picks.aware]
        for keys in picks.world:
            lines = "\n".join(shown[k] for k in keys)
            what = self.tell(lines, now)
            page.world.append(([events[k] for k in keys], what or " ".join(events[k].text for k in keys[:2])))
        chosen = "\n".join([*(f"To read: {i.title}. {w}" for i, w in page.read), *(f"World news: {w}" for _, w in page.world)])
        page.week = self.write_locally("week", lambda: [Block("In this week's digest", now, chosen[:4_000])],
                                       "Introduce the week: the main thread in the reading, then the biggest world story."
                                       if page.world else "Introduce the week's reading. Say nothing about world news.",
                                       chosen, now)
        return page

    def say_why(self, choice: Block, now: datetime) -> str:
        return self.write_locally("why", lambda: [Block("The reader", now, self.config.reader), choice],
                                  "Say what this reader would get from it.", choice.text, now)

    def subject(self, item: Item, now: datetime) -> str:
        """Which of the listed subjects an article is about. Anything but one of them counts as `OTHER`."""
        subjects = "\n".join(self.config.subjects)
        said = self.write_locally("subject", lambda: [Block("The subjects", now, subjects),
                                                      Block("The article", item.published, f"{item.title}\n{self._about(item)}")],
                                  "Which one subject is it about?", item.title, now)
        said = said.lower().strip(" .`'\"")
        return said if said in self.config.subjects else OTHER

    def tell(self, lines: str, now: datetime) -> str:
        return self.write_locally("what", lambda: [Block("World events", now, lines)], "Tell this story.", lines, now)

    def _fit(self, item: Item) -> Block:
        """The start of the article, as much as one block may hold, saying what was left out (B116)."""
        most, size = self.limits.agents["news"].max_tool_result_tokens, FIRST_TRY
        while True:
            text = item.text
            if len(text) > size:
                text = re.sub(r"\s+\S*$", "", text[:size])
                text += f"\n[{len(item.text) - len(text)} more characters left out]"
            block = Block(f"{item.title}, from {item.source}", item.published, text)
            try:
                tokens = self.appliance.count_tokens("local", "-", block.render())
            except ApplianceError as exc:
                raise ModelRefused(f"local: {exc}") from exc
            if tokens <= most:
                return block
            size = min(int(size * most / tokens * 0.95), size - 100)
            if size < 500:
                raise ModelRefused("the token counts make no sense")

    def ask_chooser(self, items: dict[str, Item], events: dict[str, Event], shown: dict[str, str],
                   now: datetime) -> digest.Picks:
        blocks = [Block("The reader", now, self.config.reader)]
        blocks += [Block(key, item.published, shown[key]) for key, item in items.items()]
        blocks += self._event_blocks([shown[key] for key in events], now)
        share = self.config.langchain
        answer = Models("news", self.appliance, self.limits, self.claude_budget_usd, self.prompts, self.unrecorded_usd).ask(
            self.chooser, "pick", blocks,
            f"At most {share['read']} in `read` and {share['aware']} in `aware` may come from LangChain. "
            "Choose, and answer with the JSON object only.", now)
        return digest.choose(answer, items, events, self.config.most_minutes, share)

    def _event_blocks(self, lines: list[str], now: datetime) -> list[Block]:
        """The world events in as many blocks as they need. Tokens are counted, not guessed (B113, B116)."""
        most, blocks, waiting = self.limits.agents["news"].max_tool_result_tokens, [], []
        for line in lines:
            if not waiting or sum(map(len, waiting[-1])) + len(line) > EVENTS_TRY:
                waiting.append([])
            waiting[-1].append(line)
        waiting.reverse()
        while waiting:
            group = waiting.pop()
            block = Block("World events", now, "\n".join(group))
            try:
                tokens = self.appliance.count_tokens(self.chooser, "-", block.render())
            except ApplianceError as exc:
                raise ModelRefused(f"{self.chooser}: {exc}") from exc
            if tokens <= most:
                blocks.append(block)
            elif len(group) > 1:
                half = len(group) // 2
                waiting += [group[half:], group[:half]]
            else:
                self.log(f"left out a world event of {tokens} tokens: too long")
        return blocks

    @staticmethod
    def _stop_if_refused(exc: ModelRefused) -> None:
        """403 from the gateway is the kill switch: stop, rather than carry on without a model."""
        cause = exc.__cause__
        if isinstance(cause, ApplianceError) and cause.status == 403:
            raise cause from exc


def _without_claude(event: dict[str, Any]) -> bool:
    return any(p.startswith(NO_CLAUDE) for p in event["payload"].get("problems", []))


def event_line(key: str, event: Event) -> str:
    outlets = ", ".join(outlet for _, outlet in event.links)
    return f"{key} ({event.day.day} {event.day:%B}; {event.topic}) {event.text} ({outlets})"
