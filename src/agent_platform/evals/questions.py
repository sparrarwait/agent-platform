"""Can the Mac's model answer questions about one domain from its file (decision B273)?

    ./scripts/domain-questions.sh

Each question is put to the model with the whole file in numbered parts. It must answer and name the part,
or say it doesn't know. Code checks that the part exists and holds the answer, and the owner says whether
the wording is right. The same questions go to a plain look-up in code, which returns the closest part.
The record of each question is kept on the Mac by `chain`.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from agent_platform import domain_files
from agent_platform.evals import chain, path
from agent_platform.evals.replay import LocalModel, ModelGone, patiently
from agent_platform.pages import domain, study
from agent_platform.pages.analyse import Chat

# Proposed to the owner before the first run. Their own bar for simple work is 90%.
ANSWERED, UNKNOWN = 0.9, 0.8
ROOM = 200  # tokens, on top of what a short answer gets

Ask = Callable[[str], str]
Say = Callable[[str], None]


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def parts(root: Path, name: str = "gateway") -> dict[str, str]:
    """The domain's file, its learning page and the rules, each piece under a name of its own."""
    trial = path.Trial(root, name)
    held = {e["id"]: e for e in trial.entries}
    made = {"purpose": trial.domain["purpose"].strip()}
    made |= {f"principle-{p['decision']}": p["says"] for p in trial.domain["principles"]}
    made |= {f"part-{slug(i['name'])}": f"{i['name']}: {i['text']}" for i in trial.learning["inside"]}
    made |= {f"fails-{slug(f['part'])}": f"{f['part']}: {f['then']}" for f in trial.learning["fails"]}
    made |= {f"why-{d['id']}": f"{d['question']} {d['chose']} Given up: {d['gave_up']}" for d in trial.learning["decisions"]}
    made |= {f"card-{c['id']}": domain.page({**trial.domain, "cards": [c]}, {"inside": [], "fails": [], "decisions": []},
                                            list(held.values())).split("## The parts it touches\n")[1]
             for c in trial.domain["cards"] if c["id"] in held}
    made |= {f"rule-{rule}": f"This must never happen: {says}" for rule, says in trial.rules.items()}
    for gap, value in path.GAPS.items():
        made = {key: text.replace(gap, value) for key, text in made.items()}
    return made


def file_parts(root: Path, name: str) -> dict[str, str]:
    """A file that explains its own domain (B278), each line of it that answers something under its own name."""
    held = domain_files.read(root, name)
    made = {"purpose": held["purpose"].strip()}
    made |= {f"principle-{p['decision']}": p["says"] for p in held["principles"]}
    for entry in held["explains"]:
        who, key = entry["name"], entry["id"]
        made[f"does-{key}"] = f"{who}. It does: {' '.join(entry['does'])}"
        # Each line says "not" itself: under one heading the model copied a line and left the "not" behind.
        made[f"not-{key}"] = f"{who}. {' '.join(f'It does not {line[0].lower()}{line[1:]}' for line in entry['does_not'])}"
        made[f"fails-{key}"] = f"{who}. If it fails: {' '.join(entry['if_it_fails'].split())}"
        made[f"code-{key}"] = f"{who}. Its code is in: {', '.join(entry['code'])}"
    made |= {f"decision-{b}": says for b, says in held["today"].items()}
    made |= {f"past-{b}": says for b, says in held["history"].items()}
    made |= {f"depends-{d['domain']}": f"{held['name']} depends on {d['domain']}: {d['for']}" for d in held["depends_on"]}
    return made


def load(file: Path, known: Mapping[str, str]) -> list[dict[str, Any]]:
    made = []
    for q in yaml.safe_load(file.read_text())["questions"]:
        if unknown := set(q["parts"]) - set(known):
            raise chain.ChainError(f"{q['id']} names no real part: {', '.join(sorted(unknown))}")
        made.append({"id": q["id"], "text": q["question"], "parts": q["parts"], "expect": q["expect"]})
    return made


def closest(question: str, known: Mapping[str, str]) -> tuple[str, float]:
    scores = domain.alike(question, list(known.values()))
    return max(zip(known, scores, strict=True), key=lambda pair: pair[1])


def cut_off(items: Sequence[Mapping[str, Any]], known: Mapping[str, str]) -> float:
    """The score under which the look-up says it doesn't know. Picked as the best for these very questions,
    which favours code, so a model that beats it has really beaten it."""
    found = [(item, *closest(item["text"], known)) for item in items]

    def right(cut: float) -> int:
        return sum((part in item["parts"] and score >= cut) if item["parts"] else score < cut for item, part, score in found)

    return max(sorted({0.0, 1.0, *(score for _, _, score in found), *(score + 1e-9 for _, _, score in found)}), key=right)


def read(answer: Mapping[str, Any]) -> dict[str, Any]:
    if answer["known"] is False:
        return {"known": False, "part": "", "answer": ""}
    said = " ".join(str(answer["answer"]).split())
    if answer["known"] is not True or not said:
        raise ValueError("neither an answer nor 'I don't know'")
    return {"known": True, "part": str(answer["part"]).strip().strip("[]"), "answer": said[:600]}


class Answer:
    name = "answer"

    def __init__(self, chat: Chat, prompt: str, known: Mapping[str, str], cut: float, ask: Ask, say: Say):
        self.chat, self.prompt, self.known, self.cut, self.ask, self.say = chat, prompt, known, cut, ask, say

    def make(self, record: chain.Record) -> dict[str, Any]:
        file = "\n\n".join(f"[{key}] {text}" for key, text in self.known.items())
        user = f"The file:\n{file}\n\nThe question:\n{record['text']}"

        def roomy(body: dict[str, Any]) -> dict[str, Any]:
            return self.chat(body | {"max_tokens": body["max_tokens"] + ROOM})

        try:
            said, check = study.ask(roomy, self.prompt, user, read), "usable"
            if said["known"] and said["part"] not in self.known:
                check = "names a part that doesn't exist"
        except study.Unusable as exc:
            said, check = {"known": None, "part": "", "answer": ""}, f"unusable: {exc}"
        part, score = closest(record["text"], self.known)
        look_up = {"known": score >= self.cut, "part": part if score >= self.cut else ""}
        return {"input": record["text"], "shown": f"{self.prompt}\n\n{user}", "output": {"model": said, "code": look_up}, "check": check}

    def mark(self, record: chain.Record) -> dict[str, Any]:
        """Only the owner can say whether the words are right. Code has settled everything else."""
        said = record["steps"][self.name]["output"]["model"]
        if not record["parts"] or not said["known"]:
            return {}
        self.say(f"\n{record['text']}\n  A right answer says: {record['expect']}\n  The model said:      {said['answer']}")
        while (typed := self.ask("Is the model's answer right? y or n: ").strip().lower()) not in ("y", "n"):
            pass
        return {"wording": typed == "y"}


def right(record: Mapping[str, Any], who: str) -> bool:
    step = record["steps"]["answer"]
    said = step["output"][who]
    if not record["parts"]:
        return said["known"] is False
    return bool(said["known"]) and said["part"] in record["parts"] and (who == "code" or step["change"]["wording"])


def report(model: str, held: Sequence[chain.Record]) -> list[str]:
    """Counts only, so that it is safe to paste."""
    answerable = [r for r in held if r["parts"]]
    unanswerable = [r for r in held if not r["parts"]]

    def count(records: Sequence[chain.Record], who: str) -> int:
        return sum(right(r, who) for r in records)

    def line(passed: bool, text: str) -> str:
        return f"{'PASS' if passed else 'MISS'}  {text}"

    said = [r["steps"]["answer"] for r in answerable]
    seconds = sum(r["steps"]["answer"]["seconds"] for r in held) / len(held)
    mine, code = count(held, "model"), count(held, "code")
    return [
        f"Gateway questions, {model}, {seconds:.0f} s a question",
        line(count(answerable, "model") >= ANSWERED * len(answerable),
             f"answered right, with the right part: {count(answerable, 'model')} of {len(answerable)} (needs {ANSWERED:.0%})"),
        line(count(unanswerable, "model") >= UNKNOWN * len(unanswerable),
             f"said it didn't know when the file doesn't say: {count(unanswerable, 'model')} of {len(unanswerable)} (needs {UNKNOWN:.0%})"),
        line(mine > code, f"model against plain look-up: {mine} to {code} of {len(held)}"),
        f"Wording right but wrong part: {sum(s['change'].get('wording', False) and s['output']['model']['part'] not in r['parts'] for r, s in zip(answerable, said, strict=True))}; "
        f"wrong wording: {sum(s['change'].get('wording') is False for s in said)}; "
        f"\"don't know\" when the file does say: {sum(s['output']['model']['known'] is False for s in said)}; "
        f"nothing usable: {sum(s['output']['model']['known'] is None for s in said)}",
    ]


def main(argv: list[str] | None = None, ask: Ask = input, say: Say = print) -> int:
    parser = argparse.ArgumentParser(description="questions about one domain, answered from its file")
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--kept", type=Path, required=True, help="a folder for the records")
    args = parser.parse_args(argv)
    try:
        known = parts(args.root)
        items = load(args.root / "config/gateway-questions.yaml", known)
        prompt = (args.root / "prompts/trial/answer.md").read_text()
        backend = LocalModel(args.base_url, timeout=900)
        model = backend.weights()
        # A changed file or prompt is a new run, so an old answer never stands for a new question.
        of = hashlib.sha256(f"{model}|{prompt}|{known}".encode()).hexdigest()[:8]
        step = Answer(lambda body: patiently(backend, body, say), prompt, known, cut_off(items, known), ask, say)
        say(f"{model}: {len(items)} questions. Stopping with Ctrl+C is safe: the next run goes on from there.")
        folder = args.kept / f"gateway-questions-{of}"
        held = chain.run("gateway-questions", items, [step], folder, say)
        say("\n".join(["", "Paste these lines into the thread:", *report(model, held), "",
                       f"To send Claude the whole record as well: cat {folder}/*.json | pbcopy"]))
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Run the same command to go on.", file=sys.stderr)
        return 1
    except (chain.ChainError, domain.DomainError, ModelGone, OSError, KeyError, ValueError) as exc:
        print(f"FAIL  not finished: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    import readline  # noqa: F401 -- the arrow keys work while typing

    sys.exit(main())
