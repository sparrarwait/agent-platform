"""Where the scout looks (decision B211), and how each page is read.

Every source is offered by its owner to programs or feed readers, and nothing it publishes forbids
automated reading for personal use. Names, links and dates come from here, never from a model.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from agent_platform.agents.web import SiteError, host_ok, one_line, plain_text, when, xml
from agent_platform.identity.registry import HOST

Get = Callable[[str], str]

RESEARCHERS = "https://latent.space/best/researchers/"
PODCASTS = "https://latent.space/podcasts/?page={page}"
EVENTS = "https://ai.engineer/llms.txt"
SPEAKERS = "https://ai.engineer/{event}/speakers.json"
RELEASES = "https://api.github.com/repos/{repo}/releases?per_page=20"
FEEDS = {
    "Google DeepMind": "https://deepmind.google/blog/rss.xml",
    "Thoughtworks": "https://www.thoughtworks.com/rss/insights.xml",
    "Simon Willison": "https://simonwillison.net/atom/entries/",
    "OWASP": "https://genai.owasp.org/feed/",
}
# The subjects on Latent Space's list that touch this platform. The rest are vision, robots and biology.
SUBJECTS = {"Agents", "Data and evaluation", "Interpretability", "Language models", "Reasoning", "Reinforcement learning",
            "Retrieval", "Safety", "Systems"}
PODCAST_PAGES = 8  # about a year of them
YEAR = timedelta(days=365)
MOST_TEXT = 4_000  # characters: well inside what one block may hold (B116)

_ATOM = "{http://www.w3.org/2005/Atom}"
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
_ROW = re.compile(r'<tr id="pick-[^"]*" class="research-row" data-values="([^"]+)">(.*?)</tr>', re.DOTALL)
_ARXIV = re.compile(r'href="https://arxiv\.org/abs/(\d{4}\.\d{4,5})')
_EVENT = re.compile(r"^\| (AI Engineer [^|]+?) \| (\d{4}-\d\d-\d\d) to [^|]+\|[^|]*\| <https://ai\.engineer/([a-z]+/\d{4})> \|$", re.MULTILINE)
_POD = re.compile(r'<h3><a href="(/p/[^"/]+/)">(.*?)</a></h3><div class="post-meta"><time datetime="([^"]+)"', re.DOTALL)


@dataclass(frozen=True)
class Item:
    """One talk, podcast, paper, post or release."""

    kind: str
    title: str
    url: str
    published: date
    text: str = ""
    source: str = ""  # the company or site it came from, if it isn't a person's
    links: tuple[str, ...] = ()  # other sites it points to, which are counted and never visited


@dataclass(frozen=True)
class Researcher:
    name: str
    org: str
    papers: tuple[str, ...]  # arXiv numbers, which say exactly who this is


@dataclass(frozen=True)
class Talk:
    name: str
    org: str
    event: str
    item: Item


def cut(text: str) -> str:
    if len(text) <= MOST_TEXT:
        return text
    kept = text[:MOST_TEXT].rsplit(None, 1)[0]
    return f"{kept}\n[{len(text) - len(kept)} more characters left out]"


def name_of(text: str) -> str:
    """A person's name without nicknames or brackets."""
    return one_line(re.sub(r"\(.*?\)|[\"“”].*?[\"“”]", " ", text), 60)


def org_of(text: str | None) -> str:
    plain = one_line(re.sub(r"\(.*?\)", " ", text or ""), 60)
    return re.sub(r",? (?:Inc|Ltd|LLC|GmbH)\.?$", "", plain)


def researchers(get: Get) -> list[Researcher]:
    """Latent Space's list of researchers, kept only where a paper says which person is meant."""
    found = []
    for values, row in _ROW.findall(get(RESEARCHERS)):
        try:
            name = name_of(json.loads(html.unescape(values))["name"])
        except (ValueError, KeyError, TypeError) as exc:
            raise SiteError("Latent Space's researcher list has changed its layout") from exc
        org = re.search(r"<small>(.*?)</small>", row, re.DOTALL)
        subject = re.search(r'class="research-field">([^<]*)', row)
        if not subject or html.unescape(subject[1]).strip() not in SUBJECTS:
            continue
        if name and (papers := tuple(dict.fromkeys(_ARXIV.findall(row)))):
            found.append(Researcher(name, org_of(plain_text(org[1])) if org else "", papers))
    if not found:
        raise SiteError("Latent Space's researcher list has changed its layout")
    return found


def podcasts(get: Get, today: date) -> list[Item]:
    """A year of episode titles. Who the guest was is worked out from the title."""
    found: dict[str, Item] = {}
    for number in range(1, PODCAST_PAGES + 1):
        page = _POD.findall(get(PODCASTS.format(page=number)))
        if not page and number == 1:
            raise SiteError("Latent Space's podcast page has changed its layout")
        for path, title, at in page:
            published = when(at)
            if published and today - YEAR <= published.date() <= today:
                url = f"https://latent.space{path}"
                found[url] = Item("Podcast", one_line(plain_text(title), 200), url, published.date(), source="Latent Space")
    return list(found.values())


def talks(get: Get, today: date) -> list[Talk]:
    """Who spoke at this year's AI Engineer events. An event without a list of speakers is passed over."""
    found, read = [], 0
    for event, day, path in _EVENT.findall(get(EVENTS)):
        on = date.fromisoformat(day)
        if not today - YEAR <= on <= today:
            continue
        try:
            speakers = json.loads(get(SPEAKERS.format(event=path)))["speakers"]
            for person in speakers:
                name, org = name_of(person["name"]), org_of(person.get("company"))
                for session in person.get("sessions") or []:
                    title = one_line(session.get("title"), 200)
                    if name and title and not re.search(r"\bintro$|^MC |outro|open q&a", title, re.IGNORECASE):
                        about = cut(plain_text(session.get("description") or ""))
                        found.append(Talk(name, org, event, Item("Talk", title, f"https://ai.engineer/{path}", on, about)))
        except SiteError as exc:
            if "HTTP 404" not in str(exc):
                raise
            continue
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise SiteError(f"{event}: a strange list of speakers") from exc
        read += 1
    if not read:
        raise SiteError("AI Engineer: no list of speakers could be read")
    return found


def posts(get: Get, source: str, since: date, today: date) -> list[Item]:
    """What one company or person posted this month, from their own feed."""
    url = FEEDS[source]
    host = url.split("/")[2]
    root, found, entries = xml(get(url), source), [], 0
    for entry in [*root.iter("item"), *root.iter(f"{_ATOM}entry")]:
        entries += 1
        atom = entry.tag.startswith(_ATOM)
        link = entry.find(f"{_ATOM}link") if atom else None
        address = one_line(link.get("href") if link is not None else entry.findtext("link"))
        at = _day(entry.findtext(f"{_ATOM}published") or entry.findtext(f"{_ATOM}updated") or entry.findtext("pubDate"))
        title = one_line(plain_text(entry.findtext(f"{_ATOM}title") or entry.findtext("title") or ""), 200)
        body = (entry.findtext(_CONTENT) or entry.findtext("description")
                or entry.findtext(f"{_ATOM}content") or entry.findtext(f"{_ATOM}summary") or "")
        address = address.split("#")[0]
        if at and since <= at <= today and title and host_ok(address, host):
            found.append(Item("Post", title, address, at, cut(plain_text(body)), source, linked(body, host)))
    if not entries:
        raise SiteError(f"{source}: the feed is empty")
    return found


def linked(body: str, own: str) -> tuple[str, ...]:
    """The names of the sites a post links to, once each. The addresses themselves are dropped."""
    names = {n.lower().removeprefix("www.") for n in re.findall(r"""href=["']https?://([\w.-]+)""", body)}
    own = own.removeprefix("www.")
    return tuple(sorted(n for n in names if HOST.fullmatch(n) and n != own and not n.endswith(f".{own}")))


def _day(text: str | None) -> date | None:
    """A feed's day. Thoughtworks leaves out the time zone, which a day doesn't need."""
    if at := when(text):
        return at.date()
    for form in ("%a, %d %b %Y %H:%M:%S", "%a, %d %b %Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%a %b %d %H:%M:%S %Y"):
        try:
            return datetime.strptime(one_line(re.sub(r"\b(?:[A-Z]{3,4})(?= \d{4}$)", "", text or "")), form).replace(tzinfo=UTC).date()
        except ValueError:
            continue
    return None


def releases(get: Get, repo: str, since: date, today: date) -> list[Item]:
    """This month's newest finished release of one project."""
    try:
        for entry in json.loads(get(RELEASES.format(repo=repo))):
            at, url = when(entry["published_at"]), one_line(entry["html_url"])
            if entry["draft"] or entry["prerelease"] or at is None or not since <= at.date() <= today:
                continue
            if host_ok(url, "github.com") and url.startswith(f"https://github.com/{repo}/"):
                name = repo.split("/")[1]
                return [Item("Release", f"{name} {one_line(entry['tag_name'], 60)}", url, at.date(), cut(plain_text(entry.get("body") or "")), name)]
    except (ValueError, KeyError, TypeError) as exc:
        raise SiteError(f"GitHub, {repo}: a strange answer") from exc
    return []
