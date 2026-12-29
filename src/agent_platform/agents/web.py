"""How an agent reads the web (decisions B168 and B201): pages fetched slowly, and turned into plain text.

Only GET, only the hosts in the agent's registry entry, and never a redirect: a page must not be
able to send the agent somewhere else. What a page says is untrusted, whatever site it is on.
"""

from __future__ import annotations

import http.client
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET  # nosemgrep: python.lang.security.use-defused-xml.use-defused-xml
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from agent_platform.agents import trail, tunnel
from agent_platform.agents.appliance import Identity, web_request

USER_AGENT = "agent-platform/1.0"  # says nothing about whose it is
PAUSE = 3.0  # seconds between requests: arXiv's limit, and Wikipedia refused some that came faster


class SiteError(Exception):
    """A site gave no usable answer."""


class Site:
    def __init__(self, identity: Identity, hosts: Collection[str], sleep: Callable[[float], None] = time.sleep,
                 *, fetched: bool = False) -> None:
        self.identity, self.hosts, self._sleep = identity, frozenset(hosts), sleep
        self.fetched = fetched  # by the gateway (B350), or through a tunnel to the site

    def get(self, url: str) -> str:
        """One page. An ApplianceError means the gateway refused; a SiteError is the site's own trouble."""
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.netloc not in self.hosts:
            raise SiteError(f"{parts.netloc or url[:60]} is not a site this agent may read")
        self._sleep(PAUSE)  # not part of how long the site took
        with trail.step(f"read {parts.netloc}"):
            return self._fetch(parts)

    def _fetch(self, parts: urllib.parse.SplitResult) -> str:
        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        try:
            if self.fetched:  # the gateway says who is asking
                status, body = web_request(self.identity, parts.netloc, path)
            else:
                status, body = tunnel.request(self.identity, parts.netloc, "GET", path, {"User-Agent": USER_AGENT}, None)
        except (OSError, http.client.HTTPException) as exc:
            raise SiteError(f"{parts.netloc}: {type(exc).__name__}") from exc
        if status != 200:  # a redirect too
            raise SiteError(f"{parts.netloc}{parts.path[:80]}: HTTP {status}")
        return body.decode("utf-8", errors="replace")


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
    lines = (one_line(line) for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def one_line(text: str | None, most: int | None = None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:most]


def xml(page: str, where: str) -> ET.Element:
    if "<!DOCTYPE" in page or "<!ENTITY" in page:  # no feed needs one, and they are how XML is used to attack
        raise SiteError(f"{where}: the feed declares its own entities")
    try:
        return ET.fromstring(page)  # noqa: S314
    except ET.ParseError as exc:
        raise SiteError(f"{where}: not a feed") from exc


def when(text: str | None) -> datetime | None:
    """A feed's date, in either usual form. None if it has none or gives no time zone."""
    for read in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            at = read((text or "").strip())
        except (ValueError, TypeError):
            continue
        return at.astimezone(UTC) if at.tzinfo else None
    return None


def host_ok(url: str, host: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" and parts.netloc == host and not re.search(r"\s", url)
