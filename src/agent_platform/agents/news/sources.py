"""Where the digest comes from (decision B168): two blogs, the papers one of them links to, and
Wikipedia's daily list of world events, whose every line names its source.

Code reads the pages. Titles, links, dates and reading times are taken from here, never from a
model. Only GET, only the hosts in the agent's registry entry, and never a redirect: a page must
not be able to send the agent somewhere else.
"""

from __future__ import annotations

import html
import http.client
import math
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET  # nosemgrep: python.lang.security.use-defused-xml.use-defused-xml
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from agent_platform.agents import tunnel
from agent_platform.agents.appliance import Identity

LATENT_SPACE = "https://latent.space/feeds/all.xml"
LANGCHAIN = "https://www.langchain.com/blog/rss.xml"
ARXIV = "https://export.arxiv.org/api/query?max_results={count}&id_list={ids}"
WORLD = "https://en.wikipedia.org/wiki/Portal:Current_events/{day:%Y_%B}_{day.day}?action=raw"
USER_AGENT = "agent-platform/1.0"  # says nothing about whose it is
PAUSE = 3.0  # seconds between requests; Wikipedia refused some that came faster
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


class SiteError(Exception):
    """A site gave no usable answer."""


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


class Site:
    def __init__(self, identity: Identity, hosts: Collection[str], sleep: Callable[[float], None] = time.sleep) -> None:
        self.identity, self.hosts, self._sleep = identity, frozenset(hosts), sleep

    def get(self, url: str) -> str:
        """One page. An ApplianceError means the gateway refused; a SiteError is the site's own trouble."""
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.netloc not in self.hosts:
            raise SiteError(f"{parts.netloc or url[:60]} is not a site this agent may read")
        self._sleep(PAUSE)
        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        try:
            status, body = tunnel.request(self.identity, parts.netloc, "GET", path, {"User-Agent": USER_AGENT}, None)
        except (OSError, http.client.HTTPException) as exc:
            raise SiteError(f"{parts.netloc}: {type(exc).__name__}") from exc
        if status != 200:  # a redirect too
            raise SiteError(f"{parts.netloc}{parts.path[:80]}: HTTP {status}")
        return body.decode("utf-8", errors="replace")


# --- pages as text ----------------------------------------------------------------------------------


class _PlainText(HTMLParser):
    """The words a reader would see, from the whole page or from one part of it. Hidden parts are left out."""

    VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
    HIDDEN = frozenset({"script", "style", "title", "noscript", "template"})
    BLOCK = frozenset("p div tr li br h1 h2 h3 h4 h5 h6 table hr blockquote pre".split())

    def __init__(self, inside: str | None) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._inside, self._wanted, self._hidden = inside, [], []  # the last two: tags open from there inwards

    def _shown(self) -> bool:
        return not self._hidden and (self._inside is None or bool(self._wanted))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag in self.BLOCK and self._shown():
            self.parts.append("\n")
        if tag in self.VOID:
            return
        style = re.sub(r"\s", "", (given.get("style") or "").lower())
        if self._hidden or tag in self.HIDDEN or "hidden" in given or "display:none" in style or "visibility:hidden" in style:
            self._hidden.append(tag)
        if self._wanted or (self._inside and self._inside in (given.get("class") or "").split()):
            self._wanted.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.BLOCK and self._shown():
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        for open_tags in (self._hidden, self._wanted):
            if tag in open_tags:
                while open_tags.pop() != tag:
                    pass
        if tag in self.BLOCK and self._shown():
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._shown():
            self.parts.append(data)


def plain_text(page: str, inside: str | None = None) -> str:
    """`inside` is the class of the one element wanted."""
    parser = _PlainText(inside)
    parser.feed(page)
    parser.close()
    lines = (_line(line) for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def _line(text: str | None, most: int | None = None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:most]


def _xml(page: str, where: str) -> ET.Element:
    if "<!DOCTYPE" in page or "<!ENTITY" in page:  # no feed needs one, and they are how XML is used to attack
        raise SiteError(f"{where}: the feed declares its own entities")
    try:
        return ET.fromstring(page)  # noqa: S314
    except ET.ParseError as exc:
        raise SiteError(f"{where}: not a feed") from exc


def _when(text: str | None) -> datetime | None:
    """A feed's date, in either usual form. None if it has none or gives no time zone."""
    for read in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            at = read((text or "").strip())
        except (ValueError, TypeError):
            continue
        return at.astimezone(UTC) if at.tzinfo else None
    return None


def _minutes(text: str, words_a_minute: int) -> int:
    return max(1, math.ceil(len(text.split()) / words_a_minute))


def _host_ok(url: str, host: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" and parts.netloc == host and not re.search(r"\s", url)


# --- the blogs --------------------------------------------------------------------------------------


def _name(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())[:30]


def latent_space(get: Callable[[str], str], since: datetime, now: datetime,
                 words_a_minute: int) -> tuple[list[Item], dict[str, datetime]]:
    """This week's posts and podcasts, and the papers they link to with the newest post's date."""
    items, papers = [], {}
    for entry in _xml(get(LATENT_SPACE), "Latent Space").iter("item"):
        at, url, title = _when(entry.findtext("pubDate")), _line(entry.findtext("link")), _line(entry.findtext("title"), 200)
        if at is None or not since <= at <= now or not title or not _host_ok(url, "latent.space"):
            continue
        body = entry.findtext(_CONTENT) or ""
        for paper in _PAPER.findall(body):
            papers[paper] = max(at, papers.get(paper, at))
        blurb = _line(plain_text(entry.findtext("description") or ""), 600)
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
    for entry in _xml(get(LANGCHAIN), "LangChain").iter("item"):
        touched, url = _when(entry.findtext("pubDate")), _line(entry.findtext("link"))
        if touched is None or touched < since or not _host_ok(url, "www.langchain.com"):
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
        at = _when(found[1]) if found else None
        if at is None:
            problems.append(f"{url}: no date")
            continue
        if not since <= at <= now:
            continue
        heading = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.DOTALL)
        title = _line(entry.findtext("title"), 200) or _line(plain_text(heading[1]) if heading else "", 200)
        blurb = _line(plain_text(entry.findtext("description") or ""), 600)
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
    for entry in _xml(get(ARXIV.format(count=len(wanted), ids=",".join(wanted))), "arXiv").iter(f"{_ATOM}entry"):
        number = re.search(r"/abs/(\d{4}\.\d{4,5})", entry.findtext(f"{_ATOM}id") or "")
        title, text = _line(entry.findtext(f"{_ATOM}title"), 200), _line(entry.findtext(f"{_ATOM}summary"), 1600)
        first = _when(entry.findtext(f"{_ATOM}published"))
        if number and number[1] in linked and title and text and first and linked[number[1]] - first <= PAPER_AGE:
            names = [_line(a.findtext(f"{_ATOM}name"), 60) for a in entry.iter(f"{_ATOM}author")]
            by = ", ".join(names[:3]) + (" and others" if len(names) > 3 else "")
            items.append(Item("paper", f"arXiv, {by}, {first:%B %Y}", title, f"https://arxiv.org/abs/{number[1]}",
                              linked[number[1]], minutes, "", text))
    return items


# --- world events -----------------------------------------------------------------------------------


_LINK = re.compile(r"\[(https?://[^\s\]]+)\s*([^\]]*)\]")


def _unwiki(text: str) -> str:
    text = re.sub(r"<!--.*?-->|<ref[^>]*/>|<ref.*?</ref>", "", text, flags=re.DOTALL)
    text = re.sub(r"\{\{(?:cvt|convert)\|([^|}]+)\|([^|}]+)[^}]*\}\}", r"\1 \2", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{slink\|(?:[^|}]*\|)*([^|}]*)\}\}", r"\1", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]|]*)\]\]", r"\1", text)
    text = re.sub(r"'{2,}|<[^>]+>|[\[\]]", "", text)
    return re.sub(r"\s+([.,;])", r"\1", _line(html.unescape(text)))


def world(page: str, day: date) -> list[Event]:
    """One day's events. A line without a source is a heading for the lines under it."""
    found, section, above = [], "", {}
    for raw in page.split("\n"):
        if head := re.match(r"^'''(.+)'''\s*$", raw):
            section, above = _unwiki(head[1]), {}
        elif bullet := re.match(r"^(\*+)\s*(.+)$", raw):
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
