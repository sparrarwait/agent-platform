"""What counts as an idea, and the list Chris reads (decisions B202 to B204).

The model says what it found in one post. Code decides whether that is an idea we keep: it must
fit the form, hold no link and no number that isn't in the post, not push a single company, and
rest on the post's own words for when to buy and when to sell.
Code also decides whether we have the prices to test it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime

from agent_platform.agents.crazy_dave.sources import Post
from agent_platform.agents.reading import checked, unfence

FIELDS = {"idea", "rule", "why", "one_company", "trades", "data", "buy_words", "sell_words"}
TRADES = {"shares": "shares", "funds": "funds", "short_selling": "selling shares short", "options": "options",
          "futures": "futures", "currencies": "currencies", "crypto": "crypto", "other": "something else"}
DATA = {"daily_prices": "daily prices", "intraday_prices": "prices within the day", "company_accounts": "company accounts",
        "news": "news", "other": "other data"}
HAVE = ("shares", "daily_prices")  # what the price history holds (B146)

# Words a post uses for getting in, and for getting out or for how long to stay in. A rule may start by selling,
# and "hold the index while it is above its average, else be in cash" says both with one verb.
_IN = re.compile(r"\b(?:buy|buys|buying|bought|purchase[sd]?|long|short|enter|enters|entry|open a|opens a|sell|sells|own|invest|hold|holds|holding)\b")
_OUT = re.compile(r"\b(?:sell|sells|selling|sold|exit|exits|exited|close|closes|closed|closing|cover|covers|hold|holds|holding|held|"
                  r"until|rebalanc\w+|stop|unwind|flat)\b")
FEWEST_WORDS = 3  # in a quote: fewer could be found in any post
_CASHTAG = re.compile(r"\$[A-Za-z]{1,6}\b")
_CAPITALS = re.compile(r"\b[A-Z]{2,6}\b")


NOT_QUOTED = "the post doesn't say when to buy and when to sell"


class Rejected(Exception):
    """The answer is not an idea we keep. The message is fixed text, never the model's words."""


@dataclass(frozen=True)
class Idea:
    rule: str
    why: str
    trades: str
    data: str
    testable: bool  # with the prices we have; it still needs its rule written as code
    source: str
    title: str
    url: str
    published: str

    def payload(self) -> dict[str, object]:
        return asdict(self)


def read(answer: str, post: Post, not_companies: Collection[str]) -> Idea | None:
    """The idea in a model's answer, or None if it found none. A malformed answer is never repaired."""
    try:
        data = json.loads(unfence(answer))
    except ValueError as exc:
        raise Rejected("not JSON") from exc
    if data == {"idea": False}:
        return None
    if not isinstance(data, dict) or set(data) != FIELDS or data["idea"] is not True:
        raise Rejected("the wrong form")
    if not all(isinstance(data[k], str) for k in FIELDS - {"idea", "one_company"}) or type(data["one_company"]) is not bool:
        raise Rejected("the wrong form")
    if data["trades"] not in TRADES or data["data"] not in DATA:
        raise Rejected("the wrong form")
    source = f"{post.title} {post.text}"
    rule, why = checked(data["rule"], source), checked(data["why"], source)
    if len(rule) < 20:
        raise Rejected("no usable rule, or a link or number that isn't in the post")
    if data["one_company"] or _names_a_company(rule, not_companies):
        raise Rejected("about one company")
    if not _quoted(data["buy_words"], source, _IN) or not _quoted(data["sell_words"], source, _OUT):
        raise Rejected(NOT_QUOTED)
    if _names_a_company(why, not_companies):
        why = ""
    return Idea(rule, why, data["trades"], data["data"], (data["trades"], data["data"]) == HAVE,
                post.source, post.title, post.url, post.published.date().isoformat())


def _plain(text: str) -> str:
    """Only the letters and digits, so quote marks, dashes and line breaks can't spoil a true quote."""
    return " ".join(re.findall(r"[^\W_]+", text.lower()))


def _quoted(words: str, source: str, about: re.Pattern[str]) -> bool:
    """Whether these words are in the post, in this order, and are about getting in or out."""
    said = _plain(words)
    return len(said.split()) >= FEWEST_WORDS and f" {said} " in f" {_plain(source)} " and bool(about.search(said))


def _names_a_company(words: str, allowed: Collection[str]) -> bool:
    """A share's symbol, written $abc or ABC. A company's ordinary name has to be caught by the model."""
    return bool(_CASHTAG.search(words)) or any(w not in allowed for w in _CAPITALS.findall(words))


def _lines(idea: Idea) -> str:
    at = datetime.fromisoformat(idea.published)
    needs = "" if idea.testable else f"  Trades {TRADES[idea.trades]}, using {DATA[idea.data]}."
    why = f"  Why it might work: {idea.why}" if idea.why else ""
    return "\n".join(x for x in (f"- {idea.rule}", why, needs, f"  {idea.source}, {at.day} {at:%B}", f"  {idea.url}") if x)


def write(now: datetime, ideas: Sequence[Idea], posts: int, notes: Sequence[str]) -> str:
    """Plain text, because Grafana shows it as it is."""
    kept = f"{len(ideas)} idea{'s' * (len(ideas) != 1)}"
    parts = [f"STRATEGY IDEAS, {now:%A} {now.day} {now:%B} {now.year}".upper(),
             f"Crazy Dave read {posts} posts and papers and kept {kept}. None has been tested, and none is advice."]
    for heading, testable in (("WE HAVE THE PRICES TO TEST THESE", True), ("THESE NEED SOMETHING WE DON'T HAVE", False)):
        if some := [i for i in ideas if i.testable is testable]:
            parts.append(f"{heading}\n\n" + "\n\n".join(_lines(i) for i in some))
    if notes:
        parts.append("ABOUT THIS LIST\n" + "\n".join(notes))
    return "\n\n".join(parts)
