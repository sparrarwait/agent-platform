"""The trial of one domain, on the owner's own ideas (decision B271).

    ./scripts/domain-trial.sh ideas.json

Each idea is answered by code alone, by the Mac's model with a small pack of facts, and by the same model
with the domain's whole page. The owner marks the answers without knowing which is which, so nothing here
says what is right. Every question and answer is kept on the Mac, and one line for each is printed.

The ideas come in a file that is never put in the repository, which is public:
    {"ideas": [{"id": "i01", "idea": "..."}], "corrections": [{"idea": "...", "answer": "extend: ..."}]}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from agent_platform.evals import study as big_test
from agent_platform.evals.replay import LocalModel, ModelGone
from agent_platform.pages import domain


def entries(root: Path) -> list[dict[str, Any]]:
    """Today's roadmap, and what is running as the big test lists it."""
    def state(item: Mapping[str, Any]) -> str:
        return "running" if item.get("built") or item.get("done") else "parked" if item.get("parked") else "planned"

    roadmap = [{"id": i["id"], "name": i["name"], "what": i.get("what", ""), "state": state(i)}
               for i in yaml.safe_load((root / "roadmap/items.yaml").read_text())["items"] if i["kind"] != "gate"]
    running = [{k: e[k] for k in ("id", "name", "what", "state")}
               for e in yaml.safe_load((root / "config/study-eval.yaml").read_text())["entries"] if e["shelf"] == "running"]
    return [*roadmap, *running]


GAPS = {"{cap}": "5", "{broker_gateway}": "off"}  # what the learning page leaves open: B50's limit, and B163's switch


class Trial:
    def __init__(self, root: Path, name: str, corrections: Sequence[Mapping[str, str]] = ()):
        self.entries, self.corrections = entries(root), corrections
        self.rules = {r["id"]: r["says"] for r in yaml.safe_load((root / "config/study-eval.yaml").read_text())["rules"]}
        self.domain = domain.load(root / "config/domains" / f"{name}.yaml", [e["id"] for e in self.entries])
        self.cards = {c["id"]: c for c in self.domain["cards"]}
        learning = yaml.safe_load((root / "learn/components" / f"{self.domain['page']}.yaml").read_text())
        self.page = domain.page(self.domain, learning, self.entries)
        for gap, value in GAPS.items():
            self.page = self.page.replace(gap, value)
        self.prompt = (root / "prompts/domain/judge.md").read_text()

    def questions(self, idea: str) -> dict[str, str]:
        """What each way of asking puts to a model."""
        close = domain.find_for_pack(idea, self.entries, self.cards)
        return {"cards": domain.pack(idea, self.entries, self.domain, self.rules, self.corrections),
                "page": domain.with_page(idea, close, self.page, self.rules),
                "claude": domain.with_page(idea, self.entries, self.page, self.rules)}

    def tasks(self, ideas: Sequence[Mapping[str, str]]) -> list[tuple[str, str, Any]]:
        made = []
        for one in ideas:
            asked = self.questions(one["idea"])
            for way in ("cards", "page"):
                of = hashlib.sha256(json.dumps([self.prompt, asked[way]]).encode()).hexdigest()[:16]

                def do(chat: Any, question: str = asked[way]) -> dict[str, Any]:
                    # What it was shown is kept beside what it said, for the review.
                    return {**domain.judge(chat, self.prompt, question, self.entries, self.rules).as_dict(), "question": question}

                made.append((f"{one['id']}-{way}", of, do))
        return made


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="one domain, on the owner's own ideas")
    parser.add_argument("ideas", type=Path)
    parser.add_argument("--domain", default="gateway")
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--kept", type=Path, help="a folder for the answers")
    parser.add_argument("--questions", action="store_true", help="print what would be asked, and what code says; ask nothing")
    args = parser.parse_args(argv)
    try:
        given = json.loads(args.ideas.read_text())
        trial = Trial(args.root, args.domain, given.get("corrections", []))
        if args.questions:
            for one in given["ideas"]:
                print(json.dumps({**one, "code": domain.by_words(one["idea"], trial.entries).as_dict(), **trial.questions(one["idea"])}, ensure_ascii=False))
            return 0
        backend = LocalModel(args.base_url, timeout=900)
        model = backend.weights()
        args.kept.mkdir(parents=True, exist_ok=True)
        tasks = trial.tasks(given["ideas"])
        print(f"{model}: {len(tasks)} questions. Stopping is safe: the next run goes on from there.", flush=True)
        results = big_test.keep_going(tasks, backend, args.kept / f"{args.domain}--{model.replace('/', '--')}.jsonl",
                                      lambda line: print(line, flush=True))
        for name, got in results.items():
            print(json.dumps({"id": name} | {k: got[k] for k in ("answer", "on", "rule", "reason", "seconds")}, ensure_ascii=False))
        print(f"DONE  {len(results)} answers. Paste everything from the first line.")
    except (domain.DomainError, ModelGone, OSError, KeyError, ValueError) as exc:
        print(f"FAIL  not finished: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
