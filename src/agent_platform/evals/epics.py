"""The trial of three steps on rough epics (decision B272).

    ./scripts/trial.sh epics.json

    spelling    code suggests fixes, and the owner rejects the wrong ones
    questions   the Mac's model asks up to three, and a fixed list asks three. The owner sees them mixed,
                not knowing which is which, and ticks the useful ones
    objectives  the Mac's model drafts them, and the owner keeps, rewords or drops each

The epics come in a file that is never put in the repository, which is public:
    {"items": [{"id": "quiet-hours", "text": "...", "own_first": true, "own": ["..."]}]}
`own_first` items get the owner's objectives written before any draft is shown. `own` holds them if the
owner has written them already. No model is ever shown them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from agent_platform.evals import chain
from agent_platform.evals.replay import LocalModel, ModelGone
from agent_platform.evals.study import patiently
from agent_platform.pages import study
from agent_platform.pages.analyse import Chat

# The fixed list. A fair rival for the model: these are the questions worth asking of almost any request.
FIXED = (
    "What will you be able to do when this is finished that you can't do now?",
    "How will you know that it works? What would you check?",
    "What should it not do, or what can be left for later?",
)
MOST_QUESTIONS, MOST_OBJECTIVES, LONGEST = 3, 5, 300
# An objective counts as kept when at least this much of the draft survives the owner's rewording.
SMALL_EDIT = 0.7
ROOM = 400  # tokens, on top of what a short answer gets

Ask = Callable[[str], str]
Say = Callable[[str], None]


# -------------------------------------------------------------------------------------------- spelling

WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
# British to American, for a checker whose list is American. The longer ending comes first.
BRITISH = (("isation", "ization"), ("ising", "izing"), ("ised", "ized"), ("iser", "izer"), ("ise", "ize"),
           ("yse", "yze"), ("our", "or"), ("tre", "ter"), ("elling", "eling"), ("elled", "eled"))


def vocabulary(root: Path) -> Counter[str]:
    """The words the project itself writes, so that its own names aren't "corrected"."""
    files = [root / "DECISIONS.md", root / "README.md", root / "roadmap/items.yaml",
             *sorted((root / "learn").rglob("*.yaml")), *sorted((root / "docs").rglob("*.md"))]
    words = Counter(w.lower() for f in files if f.is_file() for w in WORD.findall(f.read_text()))
    return Counter({w: n for w, n in words.items() if n > 1})


def _american(word: str) -> list[tuple[str, str, str]]:
    return [(word.replace(uk, us), uk, us) for uk, us in BRITISH if uk in word]


def suggestions(text: str, checker: Any, ours: Mapping[str, int]) -> list[list[str]]:
    """[wrong, right] for each word that looks misspelt. A word that is wrong but real is not seen."""
    found: dict[str, str] = {}
    for word in WORD.findall(text):
        low = word.lower()
        if len(low) < 3 or word[1:] != word[1:].lower() or low in found or low in ours:
            continue
        if low in checker or any(us in checker for us, _, _ in _american(low)):
            continue
        right = None
        if near := [w for w in (checker.candidates(low) or ()) if w in ours]:
            right = max(near, key=lambda w: (ours[w], w))
        for us, uk, american in _american(low):  # a misspelt British word is mended as British
            if right is None and (mended := checker.correction(us)) and american in mended:
                right = mended.replace(american, uk)
        right = right or checker.correction(low)
        if right and right != low:
            found[low] = right  # `mended` gives each use of the word its own capital
    return [[word, right] for word, right in found.items()]


def mended(text: str, fixes: Sequence[Sequence[str]]) -> str:
    by_word = {wrong.lower(): right for wrong, right in fixes}

    def fix(match: re.Match[str]) -> str:
        word = match[0]
        right = by_word.get(word.lower())
        if right is None:
            return word
        return right[0].upper() + right[1:] if word[0].isupper() else right

    return WORD.sub(fix, text)


def numbers(ask: Ask, prompt: str, most: int, nothing: str) -> list[int]:
    """The numbers the owner typed, from 1 to `most`. `nothing` is what to type for none of them."""
    while True:
        said = ask(prompt).strip().lower()
        if said == nothing:
            return []
        if re.fullmatch(r"\d+([ ,]+\d+)*", said) and all(1 <= n <= most for n in map(int, re.findall(r"\d+", said))):
            return sorted({int(n) for n in re.findall(r"\d+", said)})
        print(f"Numbers from 1 to {most}, please" + (f", or {nothing}." if nothing else ", or just Enter."))


class Spelling:
    name = "spelling"

    def __init__(self, checker: Any, ours: Mapping[str, int], ask: Ask, say: Say):
        self.checker, self.ours, self.ask, self.say = checker, ours, ask, say

    def make(self, record: chain.Record) -> dict[str, Any]:
        return {"input": record["text"], "shown": "", "output": suggestions(record["text"], self.checker, self.ours), "check": "code"}

    def mark(self, record: chain.Record) -> dict[str, Any]:
        found = record["steps"][self.name]["output"]
        self.say(f"\n--- Spelling: {record['id']} ---\n{record['text']}\n")
        for n, (wrong, right) in enumerate(found, 1):
            self.say(f"  {n}. {wrong} -> {right}")
        rejected = numbers(self.ask, "Numbers of the WRONG suggestions (Enter if all are right): ", len(found), "") if found else []
        accepted = [pair for n, pair in enumerate(found, 1) if n not in rejected]
        while True:
            said = self.ask("Anything it missed? As wrong=right, with commas between (Enter for none): ").strip()
            added = [[a.strip(), b.strip()] for a, _, b in (part.partition("=") for part in said.split(",") if part.strip())]
            if all(a and b for a, b in added):
                break
            self.say("Like this: my=may, idea=ideas")
        return {"accepted": accepted, "rejected": [found[n - 1] for n in rejected], "added": added,
                "text": mended(record["text"], accepted + added)}


# ------------------------------------------------------------------------------------ asking the model


def lines(answer: Mapping[str, Any], key: str, most: int) -> list[str]:
    """The model's list, if it is one of plain sentences."""
    given = answer[key]
    if not isinstance(given, list) or not all(isinstance(x, str) for x in given):
        raise ValueError(f"{key} is not a list of sentences")
    said = [" ".join(x.split())[:LONGEST] for x in given]
    said = list(dict.fromkeys(x for x in said if x))[:most]
    if not said:
        raise ValueError(f"no {key}")
    return said


def put(chat: Chat, system: str, user: str, key: str, most: int) -> tuple[list[str], str]:
    """The model's list and whether it could be used."""
    def roomy(body: dict[str, Any]) -> dict[str, Any]:
        return chat(body | {"max_tokens": body["max_tokens"] + ROOM})

    try:
        return study.ask(roomy, system, user, lambda a: lines(a, key, most)), "usable"
    except study.Unusable as exc:
        return [], f"unusable: {exc}"


class Questions:
    name = "questions"

    def __init__(self, chat: Chat, prompt: str, ask: Ask, say: Say):
        self.chat, self.prompt, self.ask, self.say = chat, prompt, ask, say

    def make(self, record: chain.Record) -> dict[str, Any]:
        text = record["steps"]["spelling"]["change"]["text"]
        user = f"The request:\n{text}"
        model, check = put(self.chat, self.prompt, user, "questions", MOST_QUESTIONS)
        mixed = [["model", q] for q in model] + [["fixed", q] for q in FIXED]
        # An order that stays the same from run to run and says nothing about who asked.
        mixed.sort(key=lambda pair: hashlib.sha256(f"{record['id']}|{pair[1]}".encode()).hexdigest())
        return {"input": text, "shown": f"{self.prompt}\n\n{user}", "output": mixed, "check": check}

    def mark(self, record: chain.Record) -> dict[str, Any]:
        mixed = record["steps"][self.name]["output"]
        self.say(f"\n--- Questions: {record['id']} ---\n{record['steps']['spelling']['change']['text']}\n")
        for n, (_, question) in enumerate(mixed, 1):
            self.say(f"  {n}. {question}")
        useful = numbers(self.ask, "Numbers of the USEFUL questions, or none: ", len(mixed), "none")
        answers = {}
        for n in useful:
            if said := self.ask(f"Your answer to {n}, if you like (Enter to skip): ").strip():
                answers[str(n)] = said
        return {"useful": useful, "answers": answers}


def _list(ask: Ask) -> list[str]:
    said: list[str] = []
    while line := ask("  > ").strip():
        said.append(line)
    return said


class Objectives:
    name = "objectives"

    def __init__(self, chat: Chat, prompt: str, ask: Ask, say: Say):
        self.chat, self.prompt, self.ask, self.say = chat, prompt, ask, say

    def before(self, record: chain.Record) -> None:
        """The owner's own objectives, written before any draft is shown, to compare with."""
        if not record.get("own_first") or record.get("own"):
            return
        self.say(f"\n--- Your own objectives first: {record['id']} ---\n{record['steps']['spelling']['change']['text']}\n")
        self.say("What should this achieve? One objective a line, then an empty line.")
        while not (said := _list(self.ask)):
            self.say("At least one, please.")
        record["own"] = said

    def make(self, record: chain.Record) -> dict[str, Any]:
        text = record["steps"]["spelling"]["change"]["text"]
        mixed, answers = record["steps"]["questions"]["output"], record["steps"]["questions"]["change"]["answers"]
        answered = "\n".join(f"Q: {mixed[int(n) - 1][1]}\nA: {a}" for n, a in answers.items())
        user = f"The request:\n{text}" + (f"\n\nWhat the owner has answered:\n{answered}" if answered else "")
        drafts, check = put(self.chat, self.prompt, user, "objectives", MOST_OBJECTIVES)
        return {"input": user, "shown": f"{self.prompt}\n\n{user}", "output": drafts, "check": check}

    def mark(self, record: chain.Record) -> dict[str, Any]:
        drafts = record["steps"][self.name]["output"]
        self.say(f"\n--- Objectives: {record['id']} ---\n{record['steps']['spelling']['change']['text']}\n")
        if not drafts:
            self.say("The model gave nothing usable.")
        kept = []
        for n, draft in enumerate(drafts, 1):
            self.say(f"  {n}. {draft}")
            while True:
                said = self.ask("Enter keeps it, d drops it, or type it as it should be: ").strip()
                if not said or said.lower() == "d" or len(said) >= 12:
                    break
                self.say("That is too short to be an objective.")
            final = draft if not said else None if said.lower() == "d" else said
            alike = 0.0 if final is None else SequenceMatcher(None, draft.lower(), final.lower()).ratio()
            kept.append({"draft": draft, "final": final, "alike": round(alike, 2)})
        self.say("Any objective it missed? One a line, then an empty line.")
        return {"objectives": kept, "added": _list(self.ask)}


# ----------------------------------------------------------------------------------------- the result


def report(model: str, held: Sequence[chain.Record]) -> list[str]:
    """Counts only, so that it is safe to paste."""
    offered, ticked = Counter(), Counter()
    drafted = small = rejected = fixes = added = unusable = 0
    for record in held:
        steps = record["steps"]
        fixes += len(steps["spelling"]["change"]["accepted"])
        rejected += len(steps["spelling"]["change"]["rejected"])
        mixed, useful = steps["questions"]["output"], steps["questions"]["change"]["useful"]
        offered.update(who for who, _ in mixed)
        ticked.update(mixed[n - 1][0] for n in useful)
        marked = steps["objectives"]["change"]
        # An epic with no usable draft counts as one objective not kept.
        drafted += len(marked["objectives"]) or 1
        small += sum(o["alike"] >= SMALL_EDIT for o in marked["objectives"])
        added += len(marked["added"])
        unusable += sum(str(steps[s]["check"]).startswith("unusable") for s in ("questions", "objectives"))
    seconds = sum(steps["seconds"] for record in held for steps in record["steps"].values())

    def mark(passed: bool) -> str:
        return "PASS" if passed else "MISS"

    useful = bool(offered["model"]) and ticked["model"] * 2 >= offered["model"]
    return [
        f"Trial of {len(held)} epics, {model}, {seconds / 60:.0f} minutes of waiting",
        f"Spelling: {fixes} suggestions right, {rejected} wrong",
        f"{mark(useful)}  model questions useful: {ticked['model']} of {offered['model']} (needs half)",
        f"{mark(ticked['model'] > ticked['fixed'])}  model against the fixed list: {ticked['model']} to {ticked['fixed']} of {offered['fixed']}",
        f"{mark(small * 2 >= drafted)}  objectives kept with small edits: {small} of {drafted} (needs half); you added {added}",
        f"Steps with nothing usable from the model: {unusable}",
    ]


def checker_of() -> Any:
    from spellchecker import SpellChecker  # only the trial needs it (the `trial` group in pyproject.toml)

    return SpellChecker()


def main(argv: list[str] | None = None, ask: Ask = input, say: Say = print) -> int:
    parser = argparse.ArgumentParser(description="three steps on rough epics, with a record of each")
    parser.add_argument("epics", type=Path)
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--kept", type=Path, required=True, help="a folder for the records")
    args = parser.parse_args(argv)
    try:
        items = json.loads(args.epics.read_text())["items"]
        backend = LocalModel(args.base_url, timeout=900)
        model = backend.weights()

        def chat(body: dict[str, Any]) -> dict[str, Any]:
            return patiently(backend, body, say)

        def prompt(name: str) -> str:
            return (args.root / "prompts/trial" / f"{name}.md").read_text()

        steps = [Spelling(checker_of(), vocabulary(args.root), ask, say),
                 Questions(chat, prompt("questions"), ask, say),
                 Objectives(chat, prompt("objectives"), ask, say)]
        say(f"{model}: {len(items)} epics, three steps. Stopping with Ctrl+C is safe: the next run goes on from there.")
        held = chain.run("epics", items, steps, args.kept / "epics", say)
        say("\n".join(["", "Paste these lines into the thread:", *report(model, held), "",
                       f"To send Claude the whole record as well: cat {args.kept / 'epics'}/*.json | pbcopy"]))
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Run the same command to go on.", file=sys.stderr)
        return 1
    except (chain.ChainError, ModelGone, OSError, KeyError, ValueError, ImportError) as exc:
        print(f"FAIL  not finished: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    import readline  # noqa: F401 -- without it macOS cuts a long pasted line short

    sys.exit(main())
