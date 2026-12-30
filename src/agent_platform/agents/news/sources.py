"""Where the digest comes from (decision B168): two blogs, the papers one of them links to, and
Wikipedia's daily list of world events, whose every line names its source.

Code reads the pages, through `agents/web.py`. Titles, links, dates and reading times are taken
from here, never from a model.
"""

from __future__ import annotations

import html
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from agent_platform.agents.web import SiteError, host_ok, one_line, plain_text, when, xml

LATENT_SPACE = "https://latent.space/feeds/all.xml"
LANGCHAIN = "https://www.langchain.com/blog/rss.xml"
ARXIV = "https://export.arxiv.org/api/query?max_results={count}&id_list={ids}"
WORLD = "https://en.wikipedia.org/wiki/Portal:Current_events/{day:%Y_%B}_{day.day}?action=raw"
SECOND_TRY = 60.0  # seconds before asking again for the days Wikipedia refused
MAX_PAGES = 45  # LangChain posts opened in a run; its feed re-dates many old posts at once
MAX_PAPERS = 15
PAPER_AGE = timedelta(days=365)  # posts also link to the classics

_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
_DURATION = "{http://www.itunes.com/dtds/podcast-1.0.dtd}duration"
_ATOM = "{http://www.w3.org/2005/Atom}"
_PAPER = re.compile(r"""href=["']https?://(?:www\.)?arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})""")
_PUBLISHED = re.compile(r'"datePublished"\s*:\s*"([^"]{10,40})"')
# Where a daily round-up's own article ends and its list of thousands of words of posts begins.
_RECAP = re.compile(r"^AI (?:Twitter|Reddit) Recap$", re.MULTILINE)


@dataclass(frozen=True)
class Item:
    kind: str  # article, paper or podcast
    source: str
    title: str
    url: str
    published: datetime
    minutes: int
    text: str  # what there is to summarise
    blurb: str = ""  # the site's own description


@dataclass(frozen=True)
class Event:
    day: date
    topic: str
    text: str
    links: tuple[tuple[str, str], ...]  # address, outlet


def _minutes(text: str, words_a_minute: int) -> int:
    return max(1, math.ceil(len(text.split()) / words_a_minute))


# --- the blogs --------------------------------------------------------------------------------------


def _name(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())[:30]


def latent_space(get: Callable[[str], str], since: datetime, now: datetime,
                 words_a_minute: int) -> tuple[list[Item], dict[str, datetime]]:
    """This week's posts and podcasts, and the papers they link to with the newest post's date."""
    items, papers = [], {}
    for entry in xml(get(LATENT_SPACE), "Latent Space").iter("item"):
        at, url, title = when(entry.findtext("pubDate")), one_line(entry.findtext("link")), one_line(entry.findtext("title"), 200)
        if at is None or not since <= at <= now or not title or not host_ok(url, "latent.space"):
            continue
        body = entry.findtext(_CONTENT) or ""
        for paper in _PAPER.findall(body):
            papers[paper] = max(at, papers.get(paper, at))
        blurb = one_line(plain_text(entry.findtext("description") or ""), 600)
        text = plain_text(body)
        if recap := _RECAP.search(text):
            text = text[:recap.start()].strip()
        length = [int(n) for n in (entry.findtext(_DURATION) or "").split(":") if n.isdigit()]
        if length:
            seconds = sum(n * 60 ** i for i, n in enumerate(reversed(length[-3:])))
            items.append(Item("podcast", "Latent Space podcast", title, url, at, max(1, round(seconds / 60)), text, blurb))
        elif text or blurb:
            items.append(Item("article", "Latent Space", title.removeprefix("[AINews] "), url, at,
                              _minutes(text or blurb, words_a_minute), text, blurb))
    spoken = {_name(i.title) for i in items if i.kind == "podcast"}
    # A podcast's transcript is posted as an article of its own, over an hour long.
    return [i for i in items if i.kind == "podcast" or _name(i.title) not in spoken], papers


def langchain(get: Callable[[str], str], since: datetime, now: datetime,
              words_a_minute: int) -> tuple[list[Item], list[str]]:
    """This week's posts. The feed's dates change whenever the site is republished, so each
    post's own page says when it was really written."""
    items, problems, opened = [], [], 0
    for entry in xml(get(LANGCHAIN), "LangChain").iter("item"):
        touched, url = when(entry.findtext("pubDate")), one_line(entry.findtext("link"))
        if touched is None or touched < since or not host_ok(url, "www.langchain.com"):
            continue
        if opened == MAX_PAGES:
            problems.append(f"LangChain: more than {MAX_PAGES} posts changed, so some were not opened")
            break
        opened += 1
        try:
            page = get(url)
        except SiteError as exc:
            problems.append(str(exc))
            continue
        found = _PUBLISHED.search(page)
        at = when(found[1]) if found else None
        if at is None:
            problems.append(f"{url}: no date")
            continue
        if not since <= at <= now:
            continue
        heading = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.DOTALL)
        title = one_line(entry.findtext("title"), 200) or one_line(plain_text(heading[1]) if heading else "", 200)
        blurb = one_line(plain_text(entry.findtext("description") or ""), 600)
        text = plain_text(page, inside="text-rich-text-v2-blog-post")
        if title and (text or blurb):
            if not text:
                problems.append(f"{url}: its text was not found")
            items.append(Item("article", "LangChain", title, url, at, _minutes(text or blurb, words_a_minute), text, blurb))
    return items, problems


def papers(get: Callable[[str], str], linked: dict[str, datetime], minutes: int) -> list[Item]:
    """The papers from the last year that this week's Latent Space posts link to."""
    wanted = sorted(linked, key=lambda p: (linked[p], p), reverse=True)[:MAX_PAPERS]
    if not wanted:
        return []
    items = []
    for entry in xml(get(ARXIV.format(count=len(wanted), ids=",".join(wanted))), "arXiv").iter(f"{_ATOM}entry"):
        number = re.search(r"/abs/(\d{4}\.\d{4,5})", entry.findtext(f"{_ATOM}id") or "")
        title, text = one_line(entry.findtext(f"{_ATOM}title"), 200), one_line(entry.findtext(f"{_ATOM}summary"), 1600)
        first = when(entry.findtext(f"{_ATOM}published"))
        if number and number[1] in linked and title and text and first and linked[number[1]] - first <= PAPER_AGE:
            names = [one_line(a.findtext(f"{_ATOM}name"), 60) for a in entry.iter(f"{_ATOM}author")]
            by = ", ".join(names[:3]) + (" and others" if len(names) > 3 else "")
            items.append(Item("paper", f"arXiv, {by}, {first:%B %Y}", title, f"https://arxiv.org/abs/{number[1]}",
                              linked[number[1]], minutes, "", text))
    return items


# --- world events -----------------------------------------------------------------------------------


_LINK = re.compile(r"\[(https?://[^\s\]]++)\s*+([^\]]*)\]")


def _unwiki(text: str) -> str:
    text = re.sub(r"<!--.*?-->|<ref[^>]*/>|<ref.*?</ref>", "", text, flags=re.DOTALL)
    text = re.sub(r"\{\{(?:cvt|convert)\|([^|}]++)\|([^|}]++)[^}]*+\}\}", r"\1 \2", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{slink\|(?:[^|}]*\|)*([^|}]*)\}\}", r"\1", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]|]*)\]\]", r"\1", text)
    text = re.sub(r"'{2,}|<[^>]+>|[\[\]]", "", text)
    return re.sub(r"(?<!\s)\s+([.,;])", r"\1", one_line(html.unescape(text)))


def world(page: str, day: date) -> list[Event]:
    """One day's events. A line without a source is a heading for the lines under it."""
    found, section, above = [], "", {}
    for raw in page.split("\n"):
        if head := re.match(r"^'''(.+)'''\s*$", raw):
            section, above = _unwiki(head[1]), {}
        elif bullet := re.match(r"^(\*++)\s*+(.+)$", raw):
            depth, line = len(bullet[1]), bullet[2]
            above = {d: t for d, t in above.items() if d < depth}
            links = tuple((url, _unwiki(outlet).strip("() ")[:40]) for url, outlet in _LINK.findall(line))
            text = _unwiki(_LINK.sub("", line))
            if links and text:
                topic = "; ".join(dict.fromkeys([section, *(above[d] for d in sorted(above)[-2:])]))
                found.append(Event(day, topic[:160], text[:700], tuple(x for x in links if x[1])[:3]))
            elif text:
                above[depth] = text
    return found


def world_events(get: Callable[[str], str], since: datetime, now: datetime,
                 sleep: Callable[[float], None] = time.sleep) -> tuple[list[Event], list[str]]:
    """The last seven days, oldest first. A day that fails is asked for once more, after a wait."""
    found: dict[date, list[Event]] = {}
    problems: dict[date, str] = {}
    days = [now.date() - timedelta(days=n) for n in range((now.date() - since.date()).days)]
    for last in (False, True):
        for day in days:
            try:
                found[day] = world(get(WORLD.format(day=day)), day)
            except SiteError as exc:
                problems[day] = str(exc)
        problems.pop(now.date(), None)  # today's page may not have been started
        days = [d for d in problems if d not in found]
        if last or not days:
            break
        sleep(SECOND_TRY)
    return [e for d in sorted(found) for e in found[d]], [problems[d] for d in sorted(days)]
