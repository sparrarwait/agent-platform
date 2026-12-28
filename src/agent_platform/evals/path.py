"""The trial of one domain, on the owner's own ideas (decision B271).

    ./scripts/domain-trial.sh ideas.json

Each idea is answered by code alone, by the Mac's model with a small pack of facts, and by the same model
with the domain's whole page. The owner marks the answers without knowing which is which, so nothing here
says what is right. Every question and answer is kept on the Mac, and one line for each is printed.

The ideas come in a file that is never put in the repository, which is public:
    {"ideas": [{"id": "i01", "idea": "...", "hide": ["entry"]}], "corrections": [{"idea": "...", "answer": "extend: ..."}]}
An idea that became an entry can have that entry hidden, so that it isn't simply matched with itself.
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
    return [e | {"shelf": "roadmap"} for e in roadmap] + [e | {"shelf": "running"} for e in running]


GAPS = {"{cap}": "5", "{broker_gateway}": "off"}  # what the learning page leaves open: B50's limit, and B163's switch

WAYS = ("cards", "page")  # what the Mac's model answers. Code and Claude are asked elsewhere


class Trial:
    def __init__(self, root: Path, name: str, corrections: Sequence[Mapping[str, str]] = ()):
        self.entries, self.corrections = entries(root), corrections
        self.rules = {r["id"]: r["says"] for r in yaml.safe_load((root / "config/study-eval.yaml").read_text())["rules"]}
        self.domain = domain.load(root / "config/domains" / f"{name}.yaml", [e["id"] for e in self.entries])
        self.cards = {c["id"]: c for c in self.domain["cards"]}
        self.learning = yaml.safe_load((root / "learn/components" / f"{self.domain['page']}.yaml").read_text())
        self.prompt = (root / "prompts/domain/judge.md").read_text()
        self.find = (root / "prompts/study/find.md").read_text()
        self.code = Path(domain.__file__).read_text()

    def shown(self, one: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The entries this idea is judged against."""
        hidden = set(one.get("hide", []))
        if unknown := hidden - {e["id"] for e in self.entries}:
            raise ValueError(f"{one['id']} hides no real entry: {', '.join(sorted(unknown))}")
        return [e for e in self.entries if e["id"] not in hidden]

    def questions(self, one: Mapping[str, Any], close: Sequence[domain.Entry]) -> dict[str, str]:
        """What each way of asking puts to a model, with the closest entries already found."""
        idea, shown = one["idea"], self.shown(one)
        page = domain.page(self.domain, self.learning, shown)
        for gap, value in GAPS.items():
            page = page.replace(gap, value)
        return {"cards": domain.pack(idea, close, self.domain, self.rules, self.corrections),
                "page": domain.with_page(idea, close, page, self.rules),
                "claude": domain.with_page(idea, shown, page, self.rules)}

    def sit(self, one: Mapping[str, Any], chat: domain.Chat) -> dict[str, Any]:
        """One idea, both ways. What the model was shown is kept beside what it said, for the review."""
        shown = self.shown(one)
        close = domain.find_for_pack(chat, self.find, one["idea"], shown, self.cards)
        asked = self.questions(one, close)
        return {"found": [e["id"] for e in close]} | {
            way: domain.judge(chat, self.prompt, asked[way], shown, self.rules).as_dict() | {"question": asked[way]} for way in WAYS}

    def tasks(self, ideas: Sequence[Mapping[str, Any]]) -> list[tuple[str, str, Any]]:
        made = []
        for one in ideas:
            # Changes with anything the model could be shown, so an old answer never stands for a new question.
            seen = [one, self.find, self.prompt, self.code, self.questions(one, self.shown(one))]
            of = hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:16]
            made.append((one["id"], of, lambda chat, one=one: self.sit(one, chat)))
        return made


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="one domain, on the owner's own ideas")
    parser.add_argument("ideas", type=Path)
    parser.add_argument("--domain", default="gateway")
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--kept", type=Path, help="a folder for the answers")
    parser.add_argument("--questions", action="store_true", help="print what Claude would be asked, and what code says; ask no model")
    args = parser.parse_args(argv)
    try:
        given = json.loads(args.ideas.read_text())
        trial = Trial(args.root, args.domain, given.get("corrections", []))
        if args.questions:
            for one in given["ideas"]:
                print(json.dumps({**one, "code": domain.by_words(one["idea"], trial.shown(one)).as_dict(), "claude": trial.questions(one, [])["claude"]}, ensure_ascii=False))
            return 0
        backend = LocalModel(args.base_url, timeout=900)
        model = backend.weights()
        args.kept.mkdir(parents=True, exist_ok=True)
        tasks = trial.tasks(given["ideas"])
        print(f"{model}: {len(tasks)} ideas. Stopping is safe: the next run goes on from there.", flush=True)
        results = big_test.keep_going(tasks, backend, args.kept / f"{args.domain}--{model.replace('/', '--')}.jsonl",
                                      lambda line: print(line, flush=True))
        for name, got in results.items():
            said = {way: {k: v for k, v in got[way].items() if k != "question"} for way in WAYS}
            print(json.dumps({"id": name, "seconds": got["seconds"], "found": got["found"]} | said, ensure_ascii=False))
        print(f"DONE  {len(results)} ideas. Paste everything from the first line.")
    except (domain.DomainError, ModelGone, OSError, KeyError, ValueError) as exc:
        print(f"FAIL  not finished: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
