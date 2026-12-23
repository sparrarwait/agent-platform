"""Facts hidden in long documents (decisions B118 and B217).

Models get worse as a prompt fills, well before it is full. Each document here is about as long as
the most an agent may send the local model (B113), and holds one fact a quarter, half or nine tenths
of the way through. Half of them also hold similar facts that would be wrong answers, and two hold
only those, so the right answer is that the document doesn't say. The idea is from RULER (NVIDIA,
arXiv 2404.06654); the text and questions are our own.

The documents are made up here, the same every time, so nothing long has to be stored.
"""

from __future__ import annotations

import random

LENGTH = 24_000  # characters: roughly 5,000 tokens, inside the 6,000 of B113
PLACES = {"early": 0.25, "middle": 0.5, "late": 0.9}
SYSTEM = ("You answer a question about a document. Use only what the document says. Answer with the figure alone, "
          "and no other words. If the document doesn't give it, answer: not stated")

# What is asked, the sentence that answers it, the answer, and sentences that nearly do.
FACTS = {
    "depot": ("How many staff worked at the Harwell depot in 2025?",
              "The Harwell depot had 417 staff in 2025.", "417",
              ("The Harwell depot had 388 staff in 2024.", "The Hartwell depot had 296 staff in 2025.",
               "The Harwell office had 152 staff in 2025.", "The Harwell depot plans to have 450 staff in 2027.")),
    "loan": ("What interest rate, in per cent, did Calder Mills pay on its 2025 loan?",
             "Calder Mills paid 6.35 per cent interest on its 2025 loan.", "6.35",
             ("Calder Mills paid 5.80 per cent interest on its 2023 loan.", "Calder Bakeries paid 7.15 per cent interest on its 2025 loan.",
              "Calder Mills earned 4.10 per cent interest on its savings in 2025.",
              "A rival had offered Calder Mills its 2025 loan at 6.90 per cent interest.")),
}

_WHO = ("The board", "The site manager", "A regional team", "The finance group", "One supplier", "The transport office",
        "The night shift", "A visiting auditor", "The planning group", "The customer desk")
_DID = ("reviewed", "described", "questioned", "agreed to", "put off", "welcomed", "asked for more detail on", "wrote up")
_WHAT = ("the plan to repaint the loading bays", "a change to the order in which vans are filled", "the new rota for weekend cover",
         "the state of the older forklift trucks", "a request for better lighting by the gate", "the way complaints are passed on",
         "the training given to new drivers", "a proposal to share storage with a neighbour", "the wording of the safety notices",
         "the trial of paper labels in place of plastic")
_THEN = ("No date was set.", "The matter will come back to the next meeting.", "Most of those present supported it.",
         "Two people asked for their doubts to be noted.", "It was felt that more could be done with what was already there.",
         "Nobody expected the cost to be large.", "The reasons are set out in an earlier note.", "Work is due to begin once the weather improves.")


def document(seed: str, sentences: dict[float, str]) -> str:
    """Dull prose with each sentence dropped in at its place, given as a share of the length."""
    draw = random.Random(seed)  # noqa: S311 - it only has to be the same each time
    parts, size, waiting = [], 0, sorted(sentences.items())
    while size < LENGTH:
        while waiting and size >= waiting[0][0] * LENGTH:
            parts.append(waiting.pop(0)[1])
        line = f"{draw.choice(_WHO)} {draw.choice(_DID)} {draw.choice(_WHAT)}. {draw.choice(_THEN)}"
        line += "\n" if draw.random() < 0.2 else ""
        parts.append(line)
        size += len(line) + 1
    return " ".join(parts + [s for _, s in waiting])


def cases() -> list[dict[str, str]]:
    """In the form of a case file's `cases`."""
    made = []
    for name, (question, fact, answer, others) in FACTS.items():
        # Spread out, and never in a fact's own place.
        near = dict(zip((0.1, 0.4, 0.65, 0.8), others, strict=True))
        texts = {f"{name}-{place}{'-similar' if extra else ''}": (extra | {at: fact}, answer)
                 for place, at in PLACES.items() for extra in ({}, near)}
        texts[f"{name}-missing"] = (near, None)
        for cid, (sentences, right) in texts.items():
            made.append({"id": f"long-{cid}", "prompt": f"{document(cid, sentences)}\n\nQuestion: {question}", "check": "regex",
                         # The figure, and no other: a unit or a full stop does no harm.
                         "expected": rf"\D*{right.replace('.', chr(92) + '.')}\D*" if right else r"(?i)\W*not stated\W*"})
    return made
