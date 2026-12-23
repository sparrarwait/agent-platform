"""Who is on the map, and in what order (decision B212). All of it is code: no model has a say.

Citations are followed one step out from the people already on the map, never further. Someone new
needs two separate kinds of source pointing at them, or a place among the engineers an area keeps
for people who build things and rarely write papers.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from agent_platform.agents.architecture_scout.openalex import MOST_AUTHORS, Author, OpenAlex, Paper
from agent_platform.agents.architecture_scout.sources import Item, Researcher, Talk
from agent_platform.agents.web import SiteError

CIRCLE, CITED, REVIEWED, OWN = "circle", "cited", "reviewed", "own"  # the kinds of source
PLACES = {True: 10, False: 15}  # in one area, for engineers and for researchers
CITED_BY = 10  # people on the map who must cite someone before it counts as a source
FULL_MARKS = 60  # cited by this many, and the citations part of the score is full
SHARED = 5  # a paper this many of them cite is looked at
MOST_PAPERS = 2_500
MOST_CHECKED = 30  # people in one area whose newest papers are looked up
QUIET, GONE = timedelta(days=183), timedelta(days=365)
READ_BACK, CITED_BACK = timedelta(days=730), timedelta(days=1_460)
WEIGHTS = {"sources": 45, "citations": 35, "recent": 20}

# An area from a title. The first that fits wins, so the narrow ones come first.
AREAS = [(area, re.compile(words, re.IGNORECASE)) for area, words in (
    ("security", r"\bsecur|injection|sandbox|jailbreak|red.?team|guardrail|adversarial|attack|backdoor|permission|safety"),
    ("evals", r"\bevals?\b|bench|evaluat|\bjudge|leaderboard|arena"),
    ("finance", r"financ|invest(?:ing|ment)|\bbanking|\btrading\b(?! off)"),
    ("coding", r"\bcod(?:e|ing|ex)\b|\bswe\b|software|pull request|program"),
    ("context", r"\bcontext\b|\bmemory\b|\brag\b|knowledge graph|retriev"),
    ("local", r"\blocal(?:ly)? |on.device|quanti[sz]|small (?:language )?model|inference|serving|speculative|\bgpus?\b|\blora\b"),
    ("design", r"\bagents?\b|\bagentic|\bmcp\b|harness|multi.agent|\btools?\b"),
    ("training", r"train|reinforc|\brl\b|reasoning|preference|scaling|open weights|language model"))]


def area_of(title: str, text: str = "") -> str:
    """The title decides if it can. A long description mentions everything."""
    return next((area for words in (title, text[:300]) for area, form in AREAS if form.search(words)), "")


def key(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name)
    return "".join(c for c in plain.casefold() if c.isalnum())


def same_person(a: str, b: str) -> bool:
    """The same surname and the same start of a first name, whichever way round they are written."""
    x, y = [[key(w) for w in n.split()] for n in (a, b)]
    if not x or not y:
        return False
    return sorted(x) == sorted(y) or (x[-1] == y[-1] and x[0][:3] == y[0][:3])


@dataclass
class Person:
    name: str
    org: str = ""
    id: str = ""  # OpenAlex's, when we are sure of it
    kinds: set[str] = field(default_factory=set)
    cited: int = 0  # people on the map who cite them, without those they have written with
    areas: Counter[str] = field(default_factory=Counter)
    works: dict[str, Item] = field(default_factory=dict)  # by address
    appearances: set[str] = field(default_factory=set)  # separate events and podcasts
    fresh: bool = False  # not on last month's map
    score: int = 0
    total: int = 0  # citations by anyone, for the check three months on

    @property
    def area(self) -> str:
        return min(self.areas, key=lambda a: (-self.areas[a], a)) if self.areas else ""

    @property
    def seen(self) -> date:
        return max((w.published for w in self.works.values()), default=date.min)

    @property
    def engineer(self) -> bool:
        """Someone we know from talks, podcasts or posts, not from papers."""
        return not self.id

    def add(self, item: Item, area: str) -> None:
        if item.url not in self.works or self.works[item.url].title == item.title:
            self.works[item.url] = item
        else:  # an event has one address for all its talks
            self.works[f"{item.url}#{len(self.works)}"] = item
        if area:
            self.areas[area] += 1


def parts(p: Person, today: date) -> dict[str, float]:
    """Each part of the score, from 0 to 1."""
    separate = min(0.5, 0.25 * max(0, len(p.appearances) - 1))
    return {"sources": min(1.0, (len(p.kinds) + separate) / 3),
            "citations": min(1.0, math.sqrt(p.cited / FULL_MARKS)),
            "recent": max(0.0, 1 - (today - p.seen) / GONE) if p.works else 0.0}


def score(p: Person, today: date) -> int:
    return round(sum(WEIGHTS[k] * v for k, v in parts(p, today).items()))


class Field:
    """One month's look at the field."""

    def __init__(self, alex: OpenAlex, today: date, problems: list[str], log: Callable[[str], None]) -> None:
        self.alex, self.today, self.problems, self.log = alex, today, problems, log
        self.people: dict[str, Person] = {}  # by name
        self.venues: Counter[str] = Counter()  # where the papers they cite in common were published

    def person(self, name: str, org: str = "") -> Person:
        p = self.people.setdefault(key(name), Person(name))
        p.org = p.org or org
        return p

    # --- who we start from ---------------------------------------------------------------------------

    def start(self, researchers: Sequence[Researcher], talks: Sequence[Talk], podcasts: Sequence[Item],
              own: Sequence[tuple[str, Item]], known: Sequence[tuple[str, str, str]]) -> None:
        """`known` is last month's map, as name, employer and OpenAlex ID."""
        for name, org, number in known:
            if number:
                self.person(name, org).id = number
        for r in researchers:
            p = self.person(r.name, r.org)
            p.kinds.add(CIRCLE)
            if not p.id:
                p.id = self._identify(r)
        for t in talks:
            if area := area_of(t.item.title, t.item.text):
                p = self.person(t.name, t.org)
                p.kinds.add(CIRCLE)
                p.appearances.add(t.event)
                p.add(t.item, area)
        for name, item in own:
            p = self.person(name)
            p.kinds.add(OWN)
            p.add(item, area_of(item.title, item.text))
        for episode in podcasts:
            for name in guests(episode.title):
                p = self.people.get(key(name)) or self.person(name)
                p.kinds.add(CIRCLE)
                p.appearances.add("podcast")
                p.add(episode, area_of(episode.title))

    def _identify(self, r: Researcher) -> str:
        """Which author of their own paper they are. A name alone is never enough."""
        for number in r.papers:
            try:
                authors = self.alex.by_arxiv(number)
            except SiteError:
                continue  # the newest papers aren't there yet
            matches = {a.id for a in authors if a.id and same_person(a.name, r.name)}
            if len(matches) == 1:
                return matches.pop()
        return ""

    # --- one step out ----------------------------------------------------------------------------------

    def widen(self) -> None:
        """Follow the citations of everyone we are sure of, and take in whom they point to."""
        seeds = {p.id: p for p in self.people.values() if p.id}
        if not seeds:
            raise SiteError("OpenAlex: nobody could be looked up")
        citing: dict[str, int] = defaultdict(int)  # paper: which seeds cite it, one bit each
        wrote_with: dict[str, int] = defaultdict(int)
        failed = 0
        for place, (number, p) in enumerate(seeds.items()):
            try:
                papers = [w for w in self.alex.recent(number, self.today - READ_BACK) if len(w.authors) <= 2 * MOST_AUTHORS]
            except SiteError as exc:
                failed += 1
                if failed == 5:
                    raise SiteError(f"OpenAlex failed five times, the last with: {exc}") from exc
                continue
            for paper in papers:
                for ref in paper.refs:
                    citing[ref] |= 1 << place
                for a in paper.authors:
                    if a.id:
                        wrote_with[a.id] |= 1 << place
            for paper in [w for w in papers if w.published <= self.today and area_of(w.title)][:2]:
                p.add(_item(paper), area_of(paper.title))
        if failed:
            self.problems.append(f"OpenAlex: {failed} people couldn't be looked up")
        shared = sorted((r for r in citing if citing[r].bit_count() >= SHARED), key=lambda r: (-citing[r].bit_count(), r))[:MOST_PAPERS]
        held = {r: citing[r] for r in shared}
        citing.clear()
        cited = [w for w in self.alex.papers(shared, self.today - CITED_BACK) if len(w.authors) <= MOST_AUTHORS and area_of(w.title)]
        self.log(f"{len(seeds)} people cite {len(cited)} papers in common")
        self.venues = Counter(w.venue for w in cited if w.venue)
        self._credit(cited, held, wrote_with, seeds)

    def _credit(self, cited: Sequence[Paper], citing: dict[str, int], wrote_with: dict[str, int], seeds: dict[str, Person]) -> None:
        """The first and last names on a paper did or led the work, so it counts for them."""
        led: dict[str, list[Paper]] = defaultdict(list)
        who: dict[str, Author] = {}
        for paper in cited:
            for a in {paper.authors[0], paper.authors[-1]} if paper.authors else ():
                if a.id:
                    led[a.id].append(paper)
                    who[a.id] = a if a.org or a.id not in who else who[a.id]
        by = {}
        for number, papers in led.items():
            bits = 0
            for paper in papers:
                bits |= citing[paper.id]
            by[number] = (bits & ~wrote_with.get(number, 0)).bit_count()
        names = Counter(key(who[n].name) for n, count in by.items() if count >= SHARED)
        checked: Counter[str] = Counter()
        for number in sorted(by, key=lambda n: (-by[n], n)):
            a, papers = who[number], sorted(led[number], key=lambda w: (-citing[w.id].bit_count(), w.id))
            p = seeds.get(number)
            if not p:
                reviewed = any(w.reviewed for w in papers)
                other = self.people.get(key(a.name))
                # Two people can share a name. Anything short of the same name and employer is left apart.
                if other and not other.id and _same_org(other.org, a.org):
                    p = other
                elif other or names[key(a.name)] > 1 or by[number] < CITED_BY or not reviewed or not a.name:
                    continue
                area = area_of(papers[0].title)
                if checked[area] == MOST_CHECKED:
                    continue
                checked[area] += 1
                newest = self._newest(number, papers)
                p = p or self.person(a.name, a.org)
                p.id = number
                for paper in newest:
                    p.add(_item(paper), area_of(paper.title))
            p.cited = by[number]
            if p.cited >= CITED_BY:
                p.kinds.add(CITED)
            if any(w.reviewed for w in papers):
                p.kinds.add(REVIEWED)
            for paper in papers[:2]:
                p.add(_item(paper, citing[paper.id].bit_count()), "")
            p.areas.update({area: n for area, n in Counter(area_of(w.title) for w in papers).items()})

    def _newest(self, number: str, papers: Sequence[Paper]) -> list[Paper]:
        """Their newest papers, but only those written with someone from the papers we found them by.

        OpenAlex can join two people with one name, and this keeps the other one's papers out.
        """
        mates = {a.id for w in papers for a in w.authors} - {number, ""}
        try:
            recent = self.alex.recent(number, self.today - GONE)
        except SiteError:
            return []
        return [w for w in recent if w.published <= self.today and area_of(w.title) and len(w.authors) <= MOST_AUTHORS
                and mates & {a.id for a in w.authors}][:2]

    # --- who gets a place ---------------------------------------------------------------------------------

    def choose(self, known: Iterable[str], most: int, most_new: int) -> list[Person]:
        """This month's map. On the first run there is no `known`, and everyone is new."""
        before = {key(n) for n in known}
        everyone = []
        for name, p in self.people.items():
            p.fresh, p.score = name not in before, score(p, self.today)
            age = self.today - p.seen if p.works else GONE
            # The big conferences are once a year, so one talk keeps an engineer in the running for a year.
            if not p.area or age >= GONE or (p.fresh and age > QUIET and not p.engineer):
                continue
            if len(p.kinds) >= 2 or p.engineer or not p.fresh:
                everyone.append(p)
        everyone.sort(key=lambda p: (-p.score, -p.seen.toordinal(), p.name))
        places, chosen, joined = Counter(), [], 0
        for p in everyone:
            if places[p.area, p.engineer] == PLACES[p.engineer] or len(chosen) == most:
                continue
            if p.fresh and before:
                if joined == most_new:
                    continue
                joined += 1
            places[p.area, p.engineer] += 1
            chosen.append(p)
        return chosen


def _item(paper: Paper, cited: int = 0) -> Item:
    said = f"Cited by {cited} people on the map" if cited else ""
    if paper.reviewed:
        said = f"{said}, and accepted at {paper.reviewed}" if said else f"Accepted at {paper.reviewed}"
    return Item("Paper", paper.title, paper.url, paper.published, f"{said}." if said else "", paper.id)


def _same_org(a: str, b: str) -> bool:
    x, y = ({w for w in re.findall(r"[a-z]{4,}", o.lower())} - {"university", "institute", "labs", "research", "states", "united"} for o in (a, b))
    return bool(x & y)


_NAME = re.compile(r"[^\W\d_][\w’'.-]*(?: [^\W\d_][\w’'.-]*){1,3}")
_NOT_A_NAME = re.compile(r"\b(?:AI|Labs?|Inc|Research|Google|OpenAI|Meta|DeepMind|Analysis|University|Special|Team|State|The|of|for|on|to)\b",
                         re.IGNORECASE)


def guests(title: str) -> list[str]:
    """The names an episode's title ends with, as in "What it is about — First Last & First Last, Company"."""
    title = re.sub(r"\(.*?\)", "", title)
    if " — " in title:
        title = re.sub(r" \| [^|]+$", "", title)  # the name of a series
    halves = re.split(r" [—–|-] | with | w/ ?", title)
    found = []
    for piece in re.split(r" & | and ", halves[-1] if len(halves) > 1 else ""):
        name = re.sub(r"^.*(?:[’']s|C[ETO]O) ", "", piece.split(",")[0]).strip()
        words = name.split()
        if _NAME.fullmatch(name) and words[0][0].isupper() and words[-1][0].isupper() and not _NOT_A_NAME.search(name):
            found.append(name)
    return found
