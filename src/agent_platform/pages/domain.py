"""Judging an idea with facts that code picked out for it (decision B271).

The model picks the few entries closest in meaning, and code adds the closest by their words. Code then puts
together a small pack of facts, and asks the model one question about it. The facts come from `config/domains/`, which holds only what is written
nowhere else, and from the learning pages. So a card or a page is always made, never edited.

    find   the closest entries. On the owner's own wording, words alone missed the right one half the time
    pack   the idea, a card for each of those, what must never happen, and past corrections on similar ideas
    page   everything there is about one domain, to compare with the pack
    judge  have it, extend it, new, or against a rule, with a reason
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from agent_platform.pages import study
from agent_platform.pages.analyse import NO_ITEM, Chat

ANSWERS = ("have", "extend", "new", "against")
CLOSE = 0.145  # how alike the words must be to count. Chosen on the shown half of the simple ideas in B270's test
BY_WORDS, MOST_CORRECTIONS, MOST_REASON = 2, 3, 400
CARD_KEYS = {"id", "does", "does_not", "examples", "decisions"}
HOME_KEYS = {"runs_through", "owns", "explains", "other_code", "today", "history", "depends_on", "measures", "unmeasured"}  # the judging above reads none of them

Entry = Mapping[str, Any]


class DomainError(ValueError):
    """A domain's file has a mistake in it."""


@dataclass(frozen=True)
class Judgement:
    answer: str = "unsure"
    on: str = ""
    rule: str = ""
    reason: str = ""

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def load(path: Path, known: Sequence[str]) -> dict[str, Any]:
    """One domain's file. Every card is about a real entry."""
    data = yaml.safe_load(path.read_text())
    if set(data) - HOME_KEYS != {"version", "id", "name", "page", "purpose", "principles", "cards"} or data["version"] != 1:
        raise DomainError(f"{path.name}: unknown or missing key")
    ids = [c["id"] for c in data["cards"]]
    if len(set(ids)) != len(ids) or not set(ids) <= set(known):
        raise DomainError(f"{path.name}: a card for no entry, or two for one")
    for card in data["cards"]:
        starts = [e["answer"].split(":")[0] for e in card["examples"]]
        if set(card) != CARD_KEYS or not card["does"] or not card["does_not"] or not set(starts) <= set(ANSWERS):
            raise DomainError(f"{path.name}: {card['id']} needs what it does, what it doesn't, and examples with a real answer")
    return data


# ------------------------------------------------------------------------------------------- finding


def _grams(text: str) -> Counter[str]:
    """Pieces of words, so that "alert" and "alerting" are alike."""
    line = f" {' '.join(re.findall('[a-z0-9]+', text.lower()))} "
    return Counter(line[i:i + n] for n in (3, 4, 5) for i in range(len(line) - n + 1))


def alike(idea: str, texts: Sequence[str]) -> list[float]:
    """How alike the idea and each text are, from 0 to 1. A piece that is in few of the texts counts for more."""
    counted = [_grams(t) for t in texts]
    among = Counter(piece for c in counted for piece in c)

    def weighed(pieces: Counter[str]) -> tuple[dict[str, float], float]:
        w = {p: (1 + math.log(n)) * math.log((len(texts) + 1) / (among[p] + 0.5)) for p, n in pieces.items()}
        return w, math.sqrt(sum(x * x for x in w.values()))

    mine, size = weighed(_grams(idea))
    scores = []
    for pieces in counted:
        theirs, other = weighed(pieces)
        scores.append(sum(x * theirs[p] for p, x in mine.items() if p in theirs) / (size * other) if size and other else 0.0)
    return scores


def find(idea: str, entries: Sequence[Entry], most: int) -> list[tuple[float, Entry]]:
    scores = alike(idea, [f"{e['name']} {e['what']}" for e in entries])
    return sorted(zip(scores, entries, strict=True), key=lambda pair: -pair[0])[:most]


def find_by_card(idea: str, entries: Sequence[Entry], cards: Mapping[str, Mapping[str, Any]], most: int = BY_WORDS) -> list[Entry]:
    """The same, but an entry with a card can also be found by any one line on it."""
    pieces = [(i, f"{e['name']} {e['what']}") for i, e in enumerate(entries)]
    for i, e in enumerate(entries):
        card = cards.get(e["id"], {})
        pieces += [(i, f"{e['name']} {x}") for x in [*card.get("does", []), *card.get("does_not", []), *(c["idea"] for c in card.get("examples", []))]]
    best = [0.0] * len(entries)
    for (i, _), score in zip(pieces, alike(idea, [text for _, text in pieces]), strict=True):
        best[i] = max(best[i], score)
    return [entries[i] for i in sorted(range(len(entries)), key=lambda i: -best[i])[:most]]


def find_for_pack(chat: Chat, prompt: str, idea: str, entries: Sequence[Entry], cards: Mapping[str, Mapping[str, Any]]) -> list[Entry]:
    """The model's picks, from the roadmap and then from what is running (B270), and code's few. If the model
    gives nothing usable, code's are all there is."""
    try:
        picked = study.ask_find(chat, prompt, idea, entries)
    except study.Unusable:
        picked = []
    names = dict.fromkeys([*picked, *(e["id"] for e in find_by_card(idea, entries, cards))])
    held = {e["id"]: e for e in entries}
    return [held[name] for name in names]


def by_words(idea: str, entries: Sequence[Entry]) -> Judgement:
    """What code says by itself. It can't tell "extend" from "have", or see that a rule is broken."""
    score, entry = find(idea, entries, 1)[0]
    if score < CLOSE:
        return Judgement("new", reason="Nothing we have uses similar words.")
    return Judgement("have", on=entry["id"], reason=f"Its words are closest to \"{entry['name']}\".")


# --------------------------------------------------------------------------------- what the model reads


def _card(entry: Entry, card: Mapping[str, Any] | None) -> str:
    lines = [f"{entry['id']} ({entry['state']}): {entry['name']}. {entry['what']}".rstrip()]
    if card:
        lines += [f"  Does: {x}" for x in card["does"]] + [f"  Does not: {x}" for x in card["does_not"]]
        lines += [f"  Example: \"{e['idea']}\" is {e['answer']}" for e in card["examples"]]
    return "\n".join(lines)


def _question(idea: str, rules: Mapping[str, str], parts: Sequence[str]) -> str:
    never = "What must never happen:\n" + "\n".join(f"- {name}: {says}" for name, says in rules.items())
    return "\n\n".join([*parts, never, f"The idea:\n{idea}"])


def corrections_for(idea: str, corrections: Sequence[Mapping[str, str]]) -> list[Mapping[str, str]]:
    """The owner's past corrections on ideas like this one. Never one on this very idea, which would be
    the answer itself."""
    others = [c for c in corrections if c["idea"].strip() != idea.strip()]
    if not others:
        return []
    ranked = sorted(zip(alike(idea, [c["idea"] for c in others]), range(len(others))), key=lambda pair: (-pair[0], pair[1]))
    return [others[i] for score, i in ranked[:MOST_CORRECTIONS] if score >= CLOSE]


def pack(idea: str, close: Sequence[Entry], domain: Mapping[str, Any], rules: Mapping[str, str],
         corrections: Sequence[Mapping[str, str]] = ()) -> str:
    cards = {c["id"]: c for c in domain["cards"]}
    parts = ["The closest entries:\n" + "\n".join(_card(e, cards.get(e["id"])) for e in close)]
    if past := corrections_for(idea, corrections):
        parts.append("Past corrections by the owner:\n" + "\n".join(f"- \"{c['idea']}\" is {c['answer']}" for c in past))
    return _question(idea, rules, parts)


def page(domain: Mapping[str, Any], learning: Mapping[str, Any], entries: Sequence[Entry]) -> str:
    """The whole of a domain in words: its file, and its learning page."""
    held = {e["id"]: e for e in entries}
    lines = [f"# {domain['name']}", domain["purpose"].strip(), "", "## Principles",
             *(f"- {p['says']} ({p['decision']})" for p in domain["principles"]),
             "", "## What it is made of", *(f"- {i['name']}: {i['text']}" for i in learning["inside"]),
             "", "## When something fails", *(f"- {f['part']}: {f['then']}" for f in learning["fails"]),
             "", "## Why it is built this way",
             *(f"- {d['question']} {d['chose']} Given up: {d['gave_up']} ({d['id']})" for d in learning["decisions"]),
             "", "## The parts it touches", *(_card(held[c["id"]], c) for c in domain["cards"] if c["id"] in held)]
    return "\n".join(lines)


def with_page(idea: str, entries: Sequence[Entry], text: str, rules: Mapping[str, str]) -> str:
    """The whole page, and one line on each entry given beside it."""
    lines = "\n".join(_card(e, None) for e in entries)
    return _question(idea, rules, [text, f"Other entries, some of which are on the page:\n{lines}"])


# ----------------------------------------------------------------------------------------------- judging


def read(answer: Mapping[str, Any], entries: Sequence[str], rules: Sequence[str]) -> Judgement:
    """The model's answer, if it names what is real. Anything else is refused."""
    said = str(answer["answer"]).strip().lower()
    if said not in ANSWERS:
        raise ValueError("not one of the four answers")
    on = study.id_or_none(answer["on"], entries) if said in ("have", "extend") else ""
    rule = study.id_or_none(answer["rule"], rules) if said == "against" else ""
    reason = " ".join(str(answer.get("reason") or "").split())[:MOST_REASON]
    if (said in ("have", "extend") and not on) or (said == "against" and not rule) or reason.lower() in NO_ITEM:
        raise ValueError("no entry, rule or reason named")
    return Judgement(said, on, rule, reason)


def judge(chat: Chat, prompt: str, question: str, entries: Sequence[Entry], rules: Mapping[str, str]) -> Judgement:
    """One question. An answer that can't be used means "unsure", which is Claude's to settle."""
    known = [e["id"] for e in entries]
    try:
        return study.ask(chat, prompt, question, lambda a: read(a, known, list(rules)))
    except study.Unusable:
        return Judgement(reason="The model gave no usable answer.")
