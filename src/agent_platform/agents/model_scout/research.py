"""One subject a month, looked into properly (decision B424).

Code picks the subject and gathers what makers and papers say about it. The Mac's own model reads each source
alone and says what it claims and whether it shows a result. Claude is then asked once what to try, watch or
drop. Code checks each step: a result must be quoted word for word from the source, and nothing is worth
trying on claims alone.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_platform.agents.model import Block
from agent_platform.agents.model_scout import field
from agent_platform.agents.model_scout.sources import HUB, REPO
from agent_platform.agents.reading import checked, unfence
from agent_platform.agents.web import SiteError, one_line, when, xml

ARXIV = "https://export.arxiv.org/api/query"
MEASURED, CLAIMED, NOTHING = EVIDENCE = ("measured", "claimed", "nothing")
TRY, WATCH, DROP = VERDICTS = ("try", "watch", "drop")
MOST_VERDICTS = 5
LONGEST = {"answer": 700, "unknown": 350, "what": 100, "why": 450}
AGAIN = timedelta(days=180)  # before the same way of squeezing is looked into again
MOST_TEXT = 3_600  # characters: tables cost more tokens than words, and one block may hold 1,500 (B116)
_OPENING = 1_200
_ATOM = "{http://www.w3.org/2005/Atom}"
_PAPER = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})")
_TELLING = re.compile(r"result|benchmark|eval|quality|limit|memory|speed|perform|accuracy|score|compar|known|valid", re.I)


class Rejected(Exception):
    """An answer we don't use. The message is fixed text, never the model's words."""


@dataclass(frozen=True)
class Method:
    """A way of squeezing: its key on the map, and where to look for papers about it."""

    id: str
    name: str
    search: str
    papers: tuple[str, ...]


@dataclass(frozen=True)
class Subject:
    id: str
    question: str
    method: str = ""
    cards: tuple[str, ...] = ()
    papers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Settings:
    live: bool
    most_read: int
    asked: tuple[Subject, ...]  # the owner's own, first
    methods: tuple[Method, ...]


@dataclass(frozen=True)
class Source:
    kind: str  # Model page or Paper
    title: str
    url: str
    at: datetime
    text: str


@dataclass(frozen=True)
class Note:
    source: Source
    claim: str
    evidence: str
    quote: str
    catch: str


# --- settings ---------------------------------------------------------------------------------------


def settings(data: Any, error: type[ValueError]) -> Settings:
    if not isinstance(data, dict) or set(data) != {"live", "most_read", "asked", "methods"} or type(data["live"]) is not bool:
        raise error("research has the wrong keys")
    if type(data["most_read"]) is not int or not 4 <= data["most_read"] <= 20:
        raise error("research most_read must be 4 to 20")

    def words(value: Any, pattern: str) -> tuple[str, ...]:
        if not isinstance(value, list) or not all(isinstance(v, str) and re.fullmatch(pattern, v) for v in value):
            raise error("research needs model names and arXiv numbers in their usual form")
        return tuple(value)

    try:
        methods = tuple(Method(k, m["name"], m["search"], words(m["papers"], r"\d{4}\.\d{4,5}")) for k, m in data["methods"].items())
        asked = tuple(Subject(s["id"], s["question"], s["method"], words(s["cards"], REPO.pattern), words(s["papers"], r"\d{4}\.\d{4,5}"))
                      for s in data["asked"])
    except (KeyError, TypeError, AttributeError) as exc:
        raise error("a research subject or method is missing something") from exc
    if {m.id for m in methods} != set(field.METHODS):
        raise error("research needs each of the map's methods, and no others")
    if len({s.id for s in asked}) != len(asked) or any(s.method not in {"", *field.METHODS} or not s.question for s in asked):
        raise error("a research subject needs its own id, a question, and a method on the map or none")
    return Settings(data["live"], data["most_read"], asked, methods)


# --- what to look into ---------------------------------------------------------------------------------


def choose(asked: Sequence[Subject], methods: Sequence[Method], done: Mapping[str, datetime], rows: Sequence[Mapping[str, Any]],
           changed: Collection[str], now: datetime) -> Subject | None:
    """The owner's subjects in order, each once. Otherwise the way of squeezing that moved most this month
    among models that don't simply work already."""
    for subject in asked:
        if subject.id not in done:
            return subject

    def busy(m: Method) -> int:
        held = [r for r in rows if m.id in r["ms"] and r["g"] in (field.MIGHT, field.RESIZE)]
        return sum(3 if r["n"] in changed else 1 for r in held)

    waiting = [m for m in methods if m.id not in done or done[m.id] < now - AGAIN]
    best = max(waiting, key=busy, default=None)
    if best is None or not busy(best):
        return None
    return Subject(best.id, f"How well does this way of making a model smaller work: {best.name.lower()}?", best.id)


# --- gathering --------------------------------------------------------------------------------------------


def telling(page: str) -> str:
    """The opening of a maker's page, then the parts that say how it did. Tables stay, because results are in them."""
    page = re.sub(r"\A---\n.*?\n---\n", "", page, flags=re.DOTALL)
    page = re.sub(r"```.*?```|<[^<>]*>|!\[[^\[\]]*\]\([^()]*\)", " ", page, flags=re.DOTALL)
    page = re.sub(r"\[([^\[\]]*)\]\([^()]*\)", r"\1", page)
    page = "\n".join(line for line in page.splitlines() if "---" not in line or line.strip(" :|-"))  # a table's rule
    parts = re.split(r"\n(?=#{1,4} )", page)
    lines = [[line for line in (one_line(raw) for raw in part.splitlines()) if line] for part in parts]
    lines = [[html.unescape(line) for line in part] for part in lines]
    whole = "\n".join(line for part in lines for line in part)
    if len(whole) <= MOST_TEXT:
        return whole
    chosen = whole[:_OPENING].rsplit("\n", 1)[0]
    for part in lines:
        words = "\n".join(part)
        if part and _TELLING.search(part[0]) and words not in chosen:
            chosen += "\n" + words
    return chosen if len(chosen) <= MOST_TEXT else chosen[:MOST_TEXT].rsplit(None, 1)[0]


def copies(rows: Sequence[Mapping[str, Any]], method: str) -> list[str]:
    """The smallest copies squeezed this way, one from each person before a second from anyone."""
    held = sorted((c[1], c[0]) for r in rows if r["g"] in (field.SHOULD, field.MIGHT, field.RESIZE) for c in r["cs"]
                  if method in field.methods([c[0]]))
    turns: dict[str, int] = {}
    ranked = []
    for size, name in held:
        who = name.split("/")[0]
        ranked.append((turns.get(who, 0), size, name))
        turns[who] = turns.get(who, 0) + 1
    return [name for *_, name in sorted(ranked)]


def model_page(get: Callable[[str], str], name: str) -> tuple[Source, list[str]] | None:
    """What a maker says, and the papers the page points to."""
    at = when(field.one(get, name).get("createdAt"))
    page = get(f"{HUB}/{name}/raw/main/README.md")
    text = telling(page)
    if at is None or len(text) < 80:
        return None
    return Source("Model page", name, f"{HUB}/{name}", at, text), list(dict.fromkeys(_PAPER.findall(page)))


def papers(get: Callable[[str], str], most: int, *, ids: Sequence[str] = (), search: str = "") -> list[Source]:
    """By number, or the closest to a search. Only a paper's own summary is read."""
    query = {"id_list": ",".join(ids)} if ids else {"search_query": search, "sortBy": "submittedDate", "sortOrder": "descending"}
    found = []
    for entry in xml(get(f"{ARXIV}?{urllib.parse.urlencode({**query, 'max_results': most})}"), "arXiv").iter(f"{_ATOM}entry"):
        number = re.search(r"/abs/(\d{4}\.\d{4,5})", entry.findtext(f"{_ATOM}id") or "")
        title, text = one_line(entry.findtext(f"{_ATOM}title"), 200), one_line(entry.findtext(f"{_ATOM}summary"), MOST_TEXT)
        at = when(entry.findtext(f"{_ATOM}published"))
        if number and title and text and at:
            found.append(Source("Paper", title, f"https://arxiv.org/abs/{number[1]}", at, text))
    return found


def gather(get: Callable[[str], str], subject: Subject, methods: Sequence[Method], rows: Sequence[Mapping[str, Any]], most: int,
           problems: list[str]) -> list[Source]:
    """At most `most` sources: half from makers and half from papers, or more of one where the other is short."""
    method = next((m for m in methods if m.id == subject.method), None)
    pages: list[Source] = []
    numbers = [*subject.papers, *(method.papers if method else ())]
    names = list(dict.fromkeys([*subject.cards, *(copies(rows, method.id) if method else [])]))
    for name in names[:most]:
        try:
            if made := model_page(get, name):
                pages.append(made[0])
                numbers += made[1][:3]
        except SiteError as exc:
            problems.append(str(exc))
    written: dict[str, Source] = {}
    for ask in ({"ids": list(dict.fromkeys(numbers))[:most]}, {"search": method.search if method else ""}):
        if any(ask.values()):
            try:
                written |= {p.url: p for p in papers(get, most, **ask) if p.url not in written}  # type: ignore[arg-type]
            except SiteError as exc:
                problems.append(str(exc))
    held = list(written.values())
    from_makers = max(most // 2, most - len(held))
    return [*pages[:from_makers], *held][:most]


# --- what the models say -------------------------------------------------------------------------------------


def _plain(text: str) -> str:
    return re.sub(r"[\s|*_`]+", " ", text).strip().lower()


def take_note(ask: Callable[[str, list[Block], str, datetime], str], question: str, source: Source, now: datetime) -> Note | None:
    """One source, read alone. The test cases come this way too."""
    blocks = [Block("The question", now, question), Block(f"{source.kind}: {source.title}", source.at, source.text)]
    return read_note(ask("read", blocks, "What does it say about the question? Answer with the JSON object only.", now), source)


def read_note(answer: str, source: Source) -> Note | None:
    """What the Mac's model took from one source, or None if it says nothing about the question."""
    try:
        data = json.loads(unfence(answer))
    except ValueError as exc:
        raise Rejected("not JSON") from exc
    if not isinstance(data, dict) or set(data) != {"claim", "evidence", "quote", "catch"} or not all(isinstance(v, str) for v in data.values()) \
            or data["evidence"] not in EVIDENCE:
        raise Rejected("the wrong form")
    if data["evidence"] == NOTHING:
        return None
    seen = f"{source.title} {source.text}"
    claim = checked(data["claim"], seen)
    if len(claim) < 20:
        raise Rejected("no usable claim, or a link or number that isn't in the text")
    quote = one_line(data["quote"], 300)
    shown = len(quote) >= 12 and re.search(r"\d", quote) and _plain(quote) in _plain(source.text)
    evidence = MEASURED if data["evidence"] == MEASURED and shown else CLAIMED  # a result nobody can find is only a claim
    return Note(source, claim, evidence, quote if evidence == MEASURED else "", checked(data["catch"], seen))


def line(note: Note) -> str:
    """One note as Claude sees it. Code says who is speaking."""
    who = "Its maker's own page" if note.source.kind == "Model page" else "A paper's own summary"
    said = f"Shows a result: \"{note.quote}\"" if note.evidence == MEASURED else "Shows no result for this."
    return f"{who}: {note.source.title}\nIt says: {note.claim}\n{said}" + (f"\nWeakness it admits: {note.catch}" if note.catch else "")


def read_verdict(answer: str, notes: Mapping[str, Note], seen: str) -> tuple[dict[str, Any], int]:
    """Claude's answer once checked, and how many of its verdicts were left out. Nothing is repaired."""
    try:
        data = json.loads(unfence(answer))
    except ValueError as exc:
        raise Rejected("not JSON") from exc
    if not isinstance(data, dict) or set(data) != {"answer", "verdicts", "unknown"} or not isinstance(data["verdicts"], list):
        raise Rejected("the wrong form")
    words = {k: _short(data[k], k, seen) for k in ("answer", "unknown")}
    if not words["answer"]:
        raise Rejected("no usable answer, or a number that isn't in the notes")
    kept = [v for given in data["verdicts"] if (v := _verdict(given, notes, seen))][:MOST_VERDICTS]
    return {**words, "verdicts": sorted(kept, key=lambda v: VERDICTS.index(v["do"]))}, len(data["verdicts"]) - len(kept)


def _short(words: Any, name: str, seen: str) -> str:
    """`checked` holds one or two sentences. An answer may be longer, so each sentence is checked alone."""
    if not isinstance(words, str) or len(words) > LONGEST[name]:
        return ""
    each = re.split(r"(?<=[.!?])\s+", one_line(words))
    return " ".join(each) if all(checked(s, seen) for s in each) else ""


def _verdict(given: Any, notes: Mapping[str, Note], seen: str) -> dict[str, Any] | None:
    if not isinstance(given, dict) or set(given) != {"do", "what", "why", "from"} or given["do"] not in VERDICTS:
        return None
    used = given["from"]
    if not isinstance(used, list) or not used or not all(isinstance(n, str) and n in notes for n in used):
        return None
    if given["do"] == TRY and not any(notes[n].evidence == MEASURED for n in used):
        return None
    what, why = (_short(given[k], k, seen) for k in ("what", "why"))
    return {"do": given["do"], "what": what, "why": why, "from": list(dict.fromkeys(used))} if what and why else None


def told(number: str, note: Note) -> dict[str, str]:
    """One source, as the journal keeps it."""
    return {"id": number, "k": note.source.kind, "t": note.source.title, "u": note.source.url, "d": note.source.at.date().isoformat(),
            "c": note.claim, "e": note.evidence, "x": note.catch}
