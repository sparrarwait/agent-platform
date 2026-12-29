"""How often a shortlist made by code holds every entry a finding case needs. No model is used.

    PYTHONPATH=src python -m agent_platform.evals.shortlist ~/platform-study/cases/cases.json

It is the most that a finding step which only picks from the shortlist could get right. It prints totals and
never a case, so that whoever words the prompts can read it without seeing the held-back ones.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Sequence
from itertools import chain, zip_longest
from pathlib import Path

from agent_platform.evals import private
from agent_platform.pages import domain

JOB = "find-related"
LENGTHS = (3, 5, 8, 10, 15, 20)
Entries = Sequence[tuple[str, str]]


def split(message: str) -> tuple[list[tuple[str, str]], str]:
    """The entries a case lists, each with its line, and its idea."""
    entries = private.LINE.findall(message)
    _, marker, after = message.rpartition("The idea:")
    return entries, (after if marker else message.rsplit("\n\n", 1)[-1]).strip()


def _ranked(entries: Entries, scores: Sequence[float]) -> list[str]:
    return [entries[n][0] for n in sorted(range(len(entries)), key=lambda n: -scores[n])]


def by_letters(idea: str, entries: Entries) -> list[str]:
    return _ranked(entries, domain.alike(idea, [f"{name} {text}" for name, text in entries]))


def by_words(idea: str, entries: Entries) -> list[str]:
    asked = private.words(idea)
    return _ranked(entries, [len(asked & private.words(f"{name} {text}")) for name, text in entries])


def by_both(idea: str, entries: Entries) -> list[str]:
    """Each way's picks in turn."""
    turns = chain.from_iterable(zip_longest(by_letters(idea, entries), by_words(idea, entries)))
    return list(dict.fromkeys(name for name in turns if name))


WAYS: dict[str, Callable[[str, Entries], list[str]]] = {"letters": by_letters, "words": by_words, "both": by_both}


def totals(cases: Sequence[dict]) -> str:
    read = [(split(c["message"]), set(c["expected"]["must"])) for c in cases]
    needing = [(entries, idea, must) for (entries, idea), must in read if must]
    sizes = sorted(len(entries) for (entries, _), _ in read)
    lines = [f"{len(cases)} cases, {len(needing)} need an entry, {len(cases) - len(needing)} need none",
             f"entries listed per case: {sizes[0]} to {sizes[-1]}" if sizes else "no cases",
             "needed entries per case that needs one: "
             + ", ".join(f"{n} in {sum(len(m) == n for _, _, m in needing)}" for n in sorted({len(m) for _, _, m in needing})),
             "", "cases where the shortlist holds every needed entry:", "length  " + "  ".join(f"{w:>7}" for w in WAYS)]
    ranked = {way: [(rank(idea, entries), must) for entries, idea, must in needing] for way, rank in WAYS.items()}
    for length in LENGTHS:
        held = [sum(must <= set(order[:length]) for order, must in ranked[way]) for way in WAYS]
        lines.append(f"{length:>6}  " + "  ".join(f"{n:>7}" for n in held))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    path = Path((argv or sys.argv[1:])[0])
    print(totals(json.loads(path.read_text())["jobs"][JOB]["cases"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
