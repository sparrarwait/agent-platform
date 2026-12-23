"""Where Crazy Dave looks (decision B201): a traders' forum, a round-up of strategy blogs, Hacker News and arXiv.

Each is read through something its owner offers to programs or feed readers. Links and dates come
from here, never from a model. Anybody can write in the first three.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from agent_platform.agents.web import SiteError, host_ok, one_line, plain_text, when, xml

FORUM = "https://www.elitetrader.com/et/forums/{forum}/index.rss"
BLOGS = "https://feeds.feedburner.com/Quantocracy"  # where quantocracy.com/feed/ sends readers
HACKER_NEWS = "https://hn.algolia.com/api/v1/search_by_date?tags=story&hitsPerPage=50&query={words}&numericFilters=created_at_i%3E{since}"
ARXIV = ("https://export.arxiv.org/api/query?search_query=%28{subjects}%29+AND+submittedDate:%5B{since}+TO+{now}%5D"
         "&sortBy=submittedDate&sortOrder=descending&max_results=100")
MOST_TEXT = 4_000  # characters: well inside what one block may hold (B116)

_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
_ATOM = "{http://www.w3.org/2005/Atom}"
_THREAD = re.compile(r"^/et/threads/[^/?#]+\.\d+/$")
# One blog post in Quantocracy's daily round-up. Its HTML isn't well formed, so tags can't be paired up.
_ENTRY = re.compile(r'<a\b([^>]*\bqo-title\b[^>]*)>(.*?)</a>(.*?)(?=<a\b[^>]*\bqo-title\b|</ul>|$)', re.DOTALL)
_HREF = re.compile(r"""\bhref=["']([^"'\s]+)["']""")


@dataclass(frozen=True)
class Post:
    source: str
    title: str
    url: str
    published: datetime
    text: str


def _cut(text: str) -> str:
    if len(text) <= MOST_TEXT:
        return text
    kept = text[:MOST_TEXT].rsplit(None, 1)[0]
    return f"{kept}\n[{len(text) - len(kept)} more characters left out]"


def forum(get: Callable[[str], str], name: str, since: datetime, now: datetime) -> list[Post]:
    """The threads with something new this week: the title and the start of the first post."""
    entries = list(xml(get(FORUM.format(forum=name)), f"Elite Trader {name}").iter("item"))
    if not entries:
        raise SiteError(f"Elite Trader {name}: the feed is empty")
    posts = []
    for entry in entries:
        at, url, title = when(entry.findtext("pubDate")), one_line(entry.findtext("link")), one_line(entry.findtext("title"), 200)
        if (at and since <= at <= now and title and host_ok(url, "www.elitetrader.com")
                and _THREAD.match(urllib.parse.urlsplit(url).path)):
            posts.append(Post("Elite Trader", title, url, at, _cut(plain_text(entry.findtext(_CONTENT) or ""))))
    return posts


def blogs(get: Callable[[str], str], since: datetime, now: datetime) -> list[Post]:
    """The blog posts Quantocracy picked this week, each with the few sentences it quotes."""
    posts, found = [], 0
    for entry in xml(get(BLOGS), "Quantocracy").iter("item"):
        at, body = when(entry.findtext("pubDate")), entry.findtext(_CONTENT) or ""
        for tag, title, rest in _ENTRY.findall(body):
            found += 1
            link = _HREF.search(tag)
            url = plain_text(link[1]) if link else ""
            name = one_line(plain_text(title), 200)
            if at and since <= at <= now and name and host_ok(url, urllib.parse.urlsplit(url).netloc):
                posts.append(Post("Quantocracy", name, url, at, _cut(plain_text(rest))))
    if not found:
        raise SiteError("Quantocracy: no blog posts found, so its layout may have changed")
    return posts


def hacker_news(get: Callable[[str], str], words: str, since: datetime, now: datetime) -> list[Post]:
    """Posts that match one search. The link is to the discussion, not to wherever the post points."""
    page = get(HACKER_NEWS.format(words=urllib.parse.quote(words), since=int(since.timestamp())))
    posts = []
    try:
        for hit in json.loads(page)["hits"]:
            number, title = str(hit["objectID"]), one_line(hit.get("title"), 200)
            at = datetime.fromtimestamp(int(hit["created_at_i"]), UTC)
            if number.isdigit() and title and since <= at <= now:
                posts.append(Post("Hacker News", title, f"https://news.ycombinator.com/item?id={number}", at,
                                  _cut(plain_text(hit.get("story_text") or ""))))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError) as exc:
        raise SiteError("Hacker News: a strange answer") from exc
    return posts


def papers(get: Callable[[str], str], subjects: Sequence[str], since: datetime, now: datetime) -> list[Post]:
    """This week's papers, by their summaries."""
    url = ARXIV.format(subjects="+OR+".join(f"cat:{s}" for s in subjects),
                       since=f"{since.astimezone(UTC):%Y%m%d%H%M}", now=f"{now.astimezone(UTC):%Y%m%d%H%M}")
    posts = []
    for entry in xml(get(url), "arXiv").iter(f"{_ATOM}entry"):
        number = re.search(r"/abs/(\d{4}\.\d{4,5})", entry.findtext(f"{_ATOM}id") or "")
        title, text = one_line(entry.findtext(f"{_ATOM}title"), 200), one_line(entry.findtext(f"{_ATOM}summary"))
        at = when(entry.findtext(f"{_ATOM}published"))
        if number and title and text and at and since <= at <= now:
            posts.append(Post("arXiv", title, f"https://arxiv.org/abs/{number[1]}", at, _cut(text)))
    return posts
