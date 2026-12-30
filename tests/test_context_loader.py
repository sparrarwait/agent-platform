"""The one way a question about a domain reaches the local model (B377)."""

import json
import re
from pathlib import Path

import pytest

from agent_platform import context_loader as loader
from agent_platform import domain_files
from agent_platform.evals import platform_questions as pq

ROOT = Path(__file__).parents[1]
PROMPT = (ROOT / "prompts" / loader.PROMPT).read_text().strip()


def reply(said):
    return {"choices": [{"message": {"content": said if isinstance(said, str) else json.dumps(said)}}]}


class Model:
    def __init__(self, said):
        self.said, self.bodies = said, []

    def chat(self, body):
        self.bodies.append(body)
        return reply(self.said)


@pytest.mark.parametrize("name", sorted(f.stem for f in (ROOT / "config/domains").glob("*.yaml")))
def test_it_sends_exactly_what_the_retest_scored(name):
    """The scores in B376 are for these words. A change to them needs a new retest."""
    retest, mine = Model({"answers": False}), Model({"answers": False})
    words = tuple((ROOT / "prompts" / p).read_text().strip() for p in pq.PROMPTS)
    pq.answers(retest, words, "What is it for?", domain_files.lines(domain_files.read(ROOT, name)))
    loader.ask(mine.chat, PROMPT, "What is it for?", loader.load(ROOT, name))
    assert mine.bodies == [retest.bodies[-1]]


@pytest.mark.parametrize(("said", "state", "text"), [
    ({"answers": True, "answer": " Every call\npasses it. "}, "answered", "Every call passes it."),
    ({"answers": False}, "not found", "The gateway: I couldn't find that in its file."),
    ({"answers": True, "answer": ""}, "unusable", None), ({"answers": True, "answer": None}, "unusable", None),
    ({"answers": "yes", "answer": "Yes."}, "unusable", None),
    ("Yes, it does.", "unusable", None), ({"known": True}, "unusable", None)])
def test_a_missing_fact_is_kept_apart_from_a_reply_that_cannot_be_read(said, state, text):
    piece = loader.load(ROOT, "gateway")
    got = loader.ask(Model(said).chat, PROMPT, "What does it do?", piece)
    assert got.state == got.record["state"] == state
    assert text is None or got.text == text
    assert got.record["domain"] == "gateway" and re.fullmatch("[0-9a-f]{64}", got.record["text_sha256"])


def test_a_model_that_cannot_be_reached_is_not_an_answer():
    def gone(_body):
        raise ConnectionError

    with pytest.raises(ConnectionError):
        loader.ask(gone, PROMPT, "What does it do?", loader.load(ROOT, "gateway"))


@pytest.mark.parametrize("name", ["", "nothing", "../agents", "gateway.yaml"])
def test_only_a_real_domain_can_be_loaded(name):
    with pytest.raises(ValueError, match="gateway, infrastructure-data"):
        loader.load(ROOT, name)


def test_the_records_win_where_a_file_disagrees_with_them(tmp_path):
    for path in ("config/models.yaml", "config/agents.yaml", "docs/decisions/enforcement.yaml", "config/domains/local-model.yaml"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        text = (ROOT / path).read_text()
        if path.endswith("local-model.yaml"):
            text = text.replace("  B114: Every run starts fresh.", "  B114: Every run starts fresh. Not built yet.")
        (tmp_path / path).write_text(text)
    piece = loader.load(tmp_path, "local-model")
    assert piece.corrected == ("B114 is built.",)
    assert piece.text.startswith("These are newer, and right where the rest differs:\nB114 is built.\n")
    assert loader.ask(Model({"answers": False}).chat, PROMPT, "?", piece).record["corrected"] == ["B114 is built."]
    assert loader.load(ROOT, "local-model").corrected == ()
