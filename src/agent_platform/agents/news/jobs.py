"""The news agent's weekly run (decisions B114 to B117, B167 to B169).

Once a week: gather the week's articles, papers, podcasts and world events; have the local model
sum up each article in a context of its own; ask Claude once to choose and comment; check the
answer; and write the digest to the journal, where Grafana shows it. If Claude can't be used, the
digest says so and lists the newest articles instead.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from agent_platform import context
from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.agents.news import digest, sources
from agent_platform.agents.news.sources import Event, Item, SiteError

UK = ZoneInfo("Europe/London")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEK = timedelta(days=7)
RETRY = timedelta(minutes=30)
TRIES = 3  # with Claude, for one digest
MAX_ITEMS, MAX_EVENTS = 40, 160
FIRST_TRY = 6_000  # characters, near the 1,500 tokens one block may have (B116)
DIGEST = "news.digest"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    run_day: str
    run_hour_uk: int
    most_minutes: int
    words_a_minute: int
    paper_minutes: int
    reader: str
    shares: dict[str, str]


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
    held = data["shares"]
    # YAML reads some words as true or false, so a symbol may need quotes.
    if not isinstance(held, dict) or len(held) > 5 or not all(
            isinstance(k, str) and re.fullmatch(r"[A-Z]{1,5}", k) and isinstance(v, str) and v for k, v in held.items()):
        raise ConfigError("shares must be up to 5 symbols, each with a name")
    return Config(**{k: v for k, v in data.items() if k != "version"})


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
        written, _ = self.appliance.events(DIGEST, due, 1)  # also across restarts
        if not written:
            self.not_before = now + RETRY  # holds only if the run stops part way
            self.run(now, due)
            self.not_before = datetime.min.replace(tzinfo=UTC)
        self.done, self.tries = due, 0
        self.summaries.clear()

    def run(self, now: datetime, due: datetime) -> None:
        items, events, problems = self.gather(now)
        shown = {key: self.describe(item, now) for key, item in items.items()}
        shown |= {key: _event_line(key, event) for key, event in events.items()}
        tried, _ = self.appliance.events("news.model_call", due, 200)
        # Answers it gave are in the journal, also from before a restart; refused calls are not.
        self.tries = max(self.tries, sum(e["payload"].get("task") == "pick" for e in tried))
        notes, choice = [], None
        if self.tries < TRIES:
            self.tries += 1
            try:
                choice = self.ask_claude(items, events, shown, now)
            except ModelRefused as exc:
                self._stop_if_refused(exc)
                if self.tries < TRIES and not isinstance(exc.__cause__, context.ContextBudgetError):
                    raise  # tick tries again in half an hour
                problems.append(f"Claude: {exc}")
        if choice is None:
            choice = digest.without_claude(items, self.config.most_minutes)
            notes.append("Claude couldn't be used this week, so these are simply the newest articles, and world news is missing.")
        if problems:
            notes.append(f"{len(problems)} thing{'s' * (len(problems) != 1)} couldn't be read, so something may be missing.")
        text = digest.write(now.astimezone(UK), choice, digest.shares(self.prices, self.config.shares, now), notes)
        self.appliance.record(DIGEST, {
            "text": text, "minutes": sum(i.minutes for i, _ in choice.read),
            "read": [i.url for i, _ in choice.read], "listen": [i.url for i, _ in choice.listen],
            "items": len(items), "events": len(events), "dropped": [d[:120] for d in choice.dropped[:20]],
            "problems": [p[:200] for p in problems[:20]]})
        self.log(f"wrote the digest from {len(items)} items and {len(events)} events, {len(problems)} problems")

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
        told = {url for e in earlier for name in ("read", "listen") for url in e["payload"].get(name, [])}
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
            try:
                # A new `Models` each time: one article, one clean context (B115).
                self.summaries[item.url] = Models("news", self.appliance, self.limits, 0, self.prompts).ask(
                    "local", "summary", [self._fit(item)], "Sum up this article.", now)[:900]
            except ModelRefused as exc:
                self._stop_if_refused(exc)
        about = self.summaries.get(item.url) or item.blurb or item.text[:600]
        return f"{item.title}\n{item.kind}, {item.source}, {item.minutes} minutes\n{about}"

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

    def ask_claude(self, items: dict[str, Item], events: dict[str, Event], shown: dict[str, str],
                   now: datetime) -> digest.Choice:
        blocks = [Block("The reader", now, self.config.reader)]
        blocks += [Block(key, item.published, shown[key]) for key, item in items.items()]
        lines: list[str] = []
        for key, event in events.items():
            if sum(map(len, lines)) + len(shown[key]) > 4_000:  # well inside what one block may hold
                blocks.append(Block("World events", now, "\n".join(lines)))
                lines = []
            lines.append(shown[key])
        if lines:
            blocks.append(Block("World events", now, "\n".join(lines)))
        answer = Models("news", self.appliance, self.limits, self.claude_budget_usd, self.prompts, self.unrecorded_usd).ask(
            "claude-sonnet", "pick", blocks, "Choose, and answer with the JSON object only.", now)
        return digest.choose(answer, items, shown, events, self.config.most_minutes)

    @staticmethod
    def _stop_if_refused(exc: ModelRefused) -> None:
        """403 from the gateway is the kill switch: stop, rather than carry on without a model."""
        cause = exc.__cause__
        if isinstance(cause, ApplianceError) and cause.status == 403:
            raise cause from exc


def _event_line(key: str, event: Event) -> str:
    outlets = ", ".join(outlet for _, outlet in event.links)
    return f"{key} ({event.day.day} {event.day:%B}; {event.topic}) {event.text} ({outlets})"
