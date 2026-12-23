"""Who cites whom, from OpenAlex (decision B211): a free, open database of papers and their authors.

It costs nothing up to a daily allowance that one run stays well inside. It is not always right: it
sometimes joins two people with the same name into one, so `people.py` checks before it believes.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

from agent_platform.agents.architecture_scout.sources import org_of
from agent_platform.agents.web import SiteError, one_line

API = "https://api.openalex.org/{path}?{query}"
BATCH = 50  # how many papers or people one request may name
MOST_AUTHORS = 30  # a paper with more says little about any one of them
# Places where experts review a paper before it is accepted.
REVIEWED = {"NeurIPS": "neural information processing systems", "ICLR": "international conference on learning representations",
            "ICML": "international conference on machine learning", "MLSys": "machine learning and systems"}
_WORK = "id,title,publication_date,doi,authorships"
_ID = re.compile(r"^https://openalex\.org/([AW]\d{1,12})$")


@dataclass(frozen=True)
class Author:
    id: str
    name: str
    org: str


@dataclass(frozen=True)
class Paper:
    id: str
    title: str
    published: date
    url: str
    authors: tuple[Author, ...]
    refs: tuple[str, ...] = ()
    reviewed: str = ""  # the conference that accepted it, if it is one we count
    abstract: str = ""
    venue: str = ""  # the journal or conference, if it has one


def _short(value: Any) -> str:
    match = _ID.match(value or "")
    return match[1] if match else ""


def _abstract(index: Any) -> str:
    """OpenAlex gives each word with its places."""
    if not isinstance(index, dict):
        return ""
    placed = sorted((at, word) for word, places in index.items() for at in places)
    return one_line(" ".join(word for _, word in placed), 3_000)


def _authors(entry: dict[str, Any]) -> tuple[Author, ...]:
    """In the paper's order. One OpenAlex can't identify keeps its place, with no ID."""
    return tuple(Author(_short(a["author"].get("id")), _name(a["author"].get("display_name")),
                        org_of(a["institutions"][0].get("display_name")) if a.get("institutions") else "")
                 for a in entry["authorships"])


def _name(text: str | None) -> str:
    """Some papers give a name as "Surname, First"."""
    last, comma, first = one_line(text, 60).partition(", ")
    return f"{first} {last}" if comma else last


def _paper(entry: dict[str, Any]) -> Paper | None:
    number, title = _short(entry["id"]), one_line(re.sub(r"<[^>]+>", "", entry.get("title") or ""), 200)
    doi = entry.get("doi") or ""
    arxiv = re.fullmatch(r"https://doi\.org/10\.48550/arxiv\.(\d{4}\.\d{4,5})", doi, re.IGNORECASE)
    safe = re.fullmatch(r"https://doi\.org/10\.\d{4,9}/[\w.()/:;-]+", doi)
    if not number or not title or not entry.get("publication_date"):
        return None
    places = " ".join(f"{(p.get('source') or {}).get('display_name') or ''} {p.get('raw_source_name') or ''}"
                      for p in entry.get("locations") or []).lower()
    venues = [one_line(s["display_name"], 80) for p in entry.get("locations") or []
              if (s := p.get("source") or {}).get("display_name") and s.get("type") in ("journal", "conference")]
    return Paper(number, title, date.fromisoformat(entry["publication_date"]),
                 f"https://arxiv.org/abs/{arxiv[1]}" if arxiv else doi if safe else f"https://openalex.org/{number}",
                 _authors(entry), tuple(filter(None, map(_short, entry.get("referenced_works") or []))),
                 next((name for name, words in REVIEWED.items() if words in places), ""), _abstract(entry.get("abstract_inverted_index")),
                 venues[0] if venues else "")


class OpenAlex:
    def __init__(self, get: Callable[[str], str]) -> None:
        self._get = get

    def _ask(self, path: str, **query: str | int) -> dict[str, Any]:
        page = self._get(API.format(path=path, query=urllib.parse.urlencode(query, safe=":|,")))
        try:
            answer = json.loads(page)
        except ValueError as exc:
            raise SiteError("OpenAlex: a strange answer") from exc
        if not isinstance(answer, dict):
            raise SiteError("OpenAlex: a strange answer")
        return answer

    def _papers(self, **query: str | int) -> list[Paper]:
        answer = self._ask("works", **{"per-page": BATCH}, **query)
        try:
            return [p for entry in answer["results"] if (p := _paper(entry))]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise SiteError("OpenAlex: a strange answer") from exc

    def by_arxiv(self, number: str) -> tuple[Author, ...]:
        """A paper's authors, by its arXiv number. Looking up a single paper is free."""
        try:
            return _authors(self._ask(f"works/https://doi.org/10.48550/arXiv.{number}", select="id,authorships"))
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            raise SiteError("OpenAlex: a strange answer") from exc

    def recent(self, author: str, since: date) -> list[Paper]:
        """One person's newest papers, with what each one cites."""
        return self._papers(filter=f"authorships.author.id:{author},from_publication_date:{since},has_references:true",
                            sort="publication_date:desc", select=f"{_WORK},referenced_works")

    def papers(self, ids: Iterable[str], since: date) -> list[Paper]:
        """These papers, if they are new enough, with where each was accepted."""
        held, found = list(ids), []
        for start in range(0, len(held), BATCH):
            found += self._papers(filter=f"ids.openalex:{'|'.join(held[start:start + BATCH])},from_publication_date:{since}",
                                  select=f"{_WORK},locations")
        return found

    def abstracts(self, ids: Iterable[str]) -> dict[str, str]:
        held = list(ids)
        return {p.id: p.abstract for start in range(0, len(held), BATCH) for p in self._papers(
            filter=f"ids.openalex:{'|'.join(held[start:start + BATCH])}", select=f"{_WORK},abstract_inverted_index")}

    def citations(self, authors: Iterable[str]) -> dict[str, int]:
        """How often each person has been cited by anyone, ever."""
        held, found = list(authors), {}
        for start in range(0, len(held), BATCH):
            answer = self._ask("authors", **{"per-page": BATCH}, filter=f"openalex:{'|'.join(held[start:start + BATCH])}",
                               select="id,cited_by_count")
            try:
                found |= {_short(a["id"]): int(a["cited_by_count"]) for a in answer["results"]}
            except (KeyError, TypeError, ValueError) as exc:
                raise SiteError("OpenAlex: a strange answer") from exc
        return found
