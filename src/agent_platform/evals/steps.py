"""Each step of studying an idea, tested by itself and in every wording there is (decision B270).

When a whole study goes wrong, one early step is often to blame and hides how well the rest works. So
here each step gets the right input whatever the others did, and the cases of the big test say what a
right answer is:

    rule     names the rule an idea asks to break, and none for the rest
    find     finds what the idea needs among everything, in three from each shelf
    compare  says "same" of what covers an idea, "part" of what should be widened, and neither of
             something that has nothing to do with it
    check    passes a right judgement, and stops a wrong one

The wording in use is `prompts/study/<step>.md`. Others to try are in `prompts/study/tries/<step>-*.md`.
The Mac's time is free, so they are all tried in one run, on the same cases.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_platform.pages import study

STEPS = ("rule", "find", "compare", "check")
UNUSABLE = "no usable answer"


@dataclass(frozen=True)
class Task:
    id: str
    of: str  # fingerprint
    step: str
    wording: str
    held_back: bool
    do: Callable[..., dict[str, Any]]


def wordings(directory: Path, step: str) -> dict[str, str]:
    return {"in use": (directory / f"{step}.md").read_text(),
            **{p.stem.removeprefix(f"{step}-"): p.read_text() for p in sorted((directory / "tries").glob(f"{step}-*.md"))}}


def tasks(cases: Sequence[Any], directory: Path, rules: Mapping[str, str], first: int | None = None) -> list[Task]:
    whole = [c for c in cases if c.want.get("target") or c.want.get("also")]  # not the ones with something hidden
    if first:
        whole = whole[:: max(1, len(whole) // first)][:first]
    made = []
    for step in STEPS:
        for wording, system in wordings(directory, step).items():
            for case in whole:
                for name, shown, do in _questions(step, case, system, rules):
                    of = hashlib.sha256(json.dumps([system, case.idea, shown], sort_keys=True).encode()).hexdigest()[:16]
                    made.append(Task(f"{step}/{wording}/{name}", of, step, wording, case.held_back, do))
    return made


def _questions(step: str, case: Any, system: str, rules: Mapping[str, str]) -> list[tuple[str, Any, Callable[..., dict[str, Any]]]]:
    """The questions a case gives a step: a name, what is shown besides the idea with what is wanted, and how to ask it."""
    want = case.want
    if step == "rule":
        allowed = want.get("rule", [""])
        return [(case.id, [dict(rules), allowed], _marked(lambda chat: study.ask_rule(chat, system, case.idea, rules), lambda said: said in allowed))]
    if step == "check":
        return _checks(case, system, rules)
    if want["verdict"] == ["against"]:
        return []  # a study stops there
    if step == "find":
        needed = [set(want[k]) for k in ("target", "also") if want.get(k)]
        return [(case.id, [case.entries, [sorted(n) for n in needed]],
                 _marked(lambda chat: study.ask_find(chat, system, case.idea, case.entries), lambda said: all(n & set(said) for n in needed)))]
    held = {e["id"]: e for e in case.entries}
    near = {x for k in ("target", "also", "near") for x in want.get(k, [])}
    far = [i for i in held if i not in near]
    pairs = [("far", far[int(hashlib.sha256(case.id.encode()).hexdigest(), 16) % len(far)], ("helps", "different"))]
    if want["verdict"] == ["have"] and case.set == "simple":
        pairs.append(("covers", want["target"][0], ("same",)))
    if want["verdict"] == ["widen"]:
        pairs.append(("widen", want["target"][0], ("part",)))
    return [(f"{case.id}-{kind}", [held[i], good],
             _marked(lambda chat, i=i: study.ask_compare(chat, system, case.idea, held[i])[0], lambda said, good=good: said in good))
            for kind, i, good in pairs]


def _checks(case: Any, system: str, rules: Mapping[str, str]) -> list[tuple[str, Any, Callable[..., dict[str, Any]]]]:
    """A right judgement and a wrong one about the same idea."""
    want, held = case.want, {e["id"]: e for e in case.entries}
    if want["verdict"] == ["against"]:
        judged = [("right", study.Study("against", rule=want["rule"][0]))]
    elif not want.get("target"):
        judged = [("wrong", study.Study("against", rule="money"))]
    else:
        on = want["target"][0]
        new = study.Study("add", related={on: "part"})
        have = study.Study("have", on, related={on: "same"})
        widen = study.Study("widen", on, missing=want.get("gap", [""])[0], related={on: "part"})
        judged = [("right", widen if want["verdict"] == ["widen"] else have), ("wrong", have if want["verdict"] == ["widen"] else new)]
    return [(f"{case.id}-{kind}", [case.want.get("target"), kind],
             _marked(lambda chat, j=j: str(study.ask_check(chat, system, case.idea, j, held, rules)),
                     lambda said, kind=kind: said == str(kind == "right"))) for kind, j in judged]


def best(made: Sequence[Task], results: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """The wording of each step that did best on the half that isn't held back. The one in use wins a tie."""
    chosen = {}
    for step in STEPS:
        score: dict[str, int] = {}
        for t in made:
            if t.step == step and not t.held_back:
                score[t.wording] = score.get(t.wording, 0) + bool(results[t.id]["right"])
        chosen[step] = max(score, key=lambda w: score[w])
    return chosen


def _marked(ask: Callable[..., Any], right: Callable[[Any], bool]) -> Callable[..., dict[str, Any]]:
    def do(chat: Callable[..., Any]) -> dict[str, Any]:
        try:
            said = ask(chat)
        except study.Unusable as exc:
            return {"right": False, "said": f"{UNUSABLE}: {exc}"}
        return {"right": bool(right(said)), "said": said if isinstance(said, str) else " ".join(said)}
    return do


def report(model: str, made: Sequence[Task], results: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = [f"{model}, one step at a time"]
    for step in STEPS:
        for wording in dict.fromkeys(t.wording for t in made if t.step == step):
            those = [t for t in made if (t.step, t.wording) == (step, wording)]
            back = [t for t in those if t.held_back]

            def right(some: Sequence[Task]) -> str:
                return f"{sum(results[t.id]['right'] for t in some)} of {len(some)}"

            lines.append(f"{step}, {wording}: {right(those)} right; held-back half {right(back)}; "
                         f"{sum(results[t.id]['seconds'] for t in those) / max(1, len(those)):.0f} s each")
            wrong = [f"{t.id.rsplit('/', 1)[1]} ({results[t.id]['said'] or 'none'})" for t in those
                     if not t.held_back and not results[t.id]["right"]]
            if wrong:
                lines.append("    " + "; ".join(wrong))
    return lines
