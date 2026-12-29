"""Finding entries a few at a time (B279)."""

import json
import shutil
from pathlib import Path

from agent_platform.evals import harness, in_groups, private

ROOT = Path(__file__).parents[1]
NAMES = [f"entry-{n}" for n in range(25)]
MESSAGE = "On the roadmap:\n" + "\n".join(f"- {n}: Something." for n in NAMES) + "\n\nThe idea:\nDo a thing."


class Model:
    """Picks those of `wanted` that it is shown."""

    def __init__(self, *wanted):
        self.wanted, self.shown = wanted, []

    def count_tokens(self, system, user):
        return 1

    def chat(self, body):
        user = body["messages"][1]["content"]
        self.shown.append(user)
        said = {"entries": [n for n in self.wanted if f"- {n}:" in user]}
        return {"choices": [{"message": {"content": json.dumps(said)}}]}


def test_every_entry_is_seen_and_the_winners_are_chosen_between():
    model = Model("entry-3", "entry-24")
    assert in_groups.answer(model, "group", "final", MESSAGE) == '{"entries": ["entry-3", "entry-24"]}'
    assert len(model.shown) == 4 and all(f"- {n}:" in "".join(model.shown[:3]) for n in NAMES)
    assert "- entry-4:" not in model.shown[3]


def test_none_is_an_answer_and_silence_is_not():
    assert in_groups.answer(Model(), "group", "final", MESSAGE) == '{"entries": []}'

    class Mute(Model):
        def chat(self, body):
            return {"choices": [{"message": {"content": "no idea"}}]}

    assert in_groups.answer(Mute(), "group", "final", MESSAGE) == ""


def test_needed_and_stray_names_are_reported_apart(tmp_path):
    shutil.copytree(ROOT / "prompts", tmp_path / "prompts")
    case = {"id": "one", "message": MESSAGE, "check": "entries", "expected": {"must": ["entry-3", "entry-5"], "may": []}}
    loop = {"trigger": "a run", "check": "code", "tries": 1, "hands_over": "never"}
    (tmp_path / "cases.json").write_text(json.dumps(
        {"version": 1, "jobs": {"find-related": {"system": "study/find.md", "max_tokens": 50, "loop": loop, "cases": [case]}}}))
    found, _ = private.load(tmp_path, tmp_path / "prompts")
    job = harness.private_job(found[0])
    score = harness.sit(job, Model("entry-3", "entry-9"), 1, harness.Claude(tmp_path / "none"), lambda _: None)
    assert "Mac's model: needed entries found 1 of 2, stray names 1 of 2 named" in harness.report("a model", [score], 1)
