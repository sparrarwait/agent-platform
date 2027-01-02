"""The chat on every page of the app (B436): the Mac's model answers, and one press saves it for Claude."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from agent_platform import pages
from agent_platform.agents.analyst import jobs
from agent_platform.host import analyst
from agent_platform.pages import grouping, server
from agent_platform.pages.asks import Asks
from agent_platform.pages.chat import Chat, scrub
from agent_platform.pages.roadmap import Refused

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2027, 1, 2, 15, 0, tzinfo=UTC)
TOLD = {"today": "The Today screen.", "area": "One area."}


def message(**over):
    return {"page": "today", "type": "question", "text": "Is the switch on?", "seen": "Kill switch Off", **over}


@pytest.fixture
def chat(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "pages.json").write_text(json.dumps(TOLD))
    (tmp_path / "analyses.json").write_text(json.dumps({"ready": True, "answers": {}, "chat": {}}))
    return Chat(tmp_path / "state", tmp_path / "analyses.json", tmp_path / "pages.json", now=lambda: NOW)


def answered(tmp_path, chat, reply):
    [entry] = [e for e in chat.view()["entries"] if e["reply"] is None]
    said = {entry["id"]: {"at": NOW.isoformat(), "why": reply, "model": "a model"}}
    (tmp_path / "analyses.json").write_text(json.dumps({"ready": True, "answers": {}, "chat": said}))


def test_a_message_reaches_the_model_and_its_answer_reaches_the_page(chat, tmp_path):
    chat.say(message())
    [path] = (tmp_path / "state/asks").glob("*.json")
    ask = analyst.read_ask(path)
    assert ask["kind"] == "chat" and ask["seen"] == "Kill switch Off" and ask["about"] == TOLD["today"]
    assert Asks(tmp_path / "state/asks", tmp_path / "analyses.json").view()["waiting"] == {}  # not the roadmap's
    desk = analyst.Desk(tmp_path / "state/asks", tmp_path / "agent", tmp_path / "kept.jsonl", tmp_path / "analyses.json")
    answer = {"run": ask["run"], "at": NOW.isoformat(), "verdict": "chat", "item": "", "why": "It is off.", "said": [],
              "replies": [], "prompts": {}}
    assert len(answer["why"]) <= jobs.MOST_CHAT
    desk.file(ask, answer, "a model")
    desk.show(True)
    assert "Kill switch Off" not in (tmp_path / "kept.jsonl").read_text()  # a screen isn't kept
    [entry] = chat.view()["entries"]
    assert entry["reply"] == "It is off." and chat.view()["waiting"] == 0


def test_only_a_real_page_and_a_few_questions(chat):
    for wrong in (message(page="nowhere"), message(type="order"), message(text=" "), message(text="x" * 1001), {**message(), "more": 1}):
        with pytest.raises(Refused):
            chat.say(wrong)
    for _ in range(3):
        chat.say(message(page="area/security"))
    with pytest.raises(Refused):
        chat.say(message())


def test_with_nobody_to_answer_it_is_still_kept(chat, tmp_path):
    (tmp_path / "analyses.json").unlink()
    chat.say(message(type="feature", text="A dark mode"))
    assert not (tmp_path / "state/asks").exists() and chat.view()["unsaved"] == 1


def test_an_answer_that_never_comes_is_given_up_on(chat):
    chat.say(message())
    chat.now = lambda: NOW + timedelta(hours=4)
    assert chat.view()["waiting"] == 0


def test_the_file_for_claude_has_only_what_is_new_and_nothing_private(chat, tmp_path):
    private = "Mail sparrow@example.com, key sk-abcdef1234567890, ring 07700 900123, HX7 5TT"
    chat.say(message(type="comment", text=private))
    with pytest.raises(Refused):
        chat.save_for_claude()  # still waiting for its answer
    answered(tmp_path, chat, "Noted.")
    chat.save_for_claude()
    [made] = (tmp_path / "state/for-claude").glob("*.md")
    text = made.read_text()
    assert "Noted." in text and "not orders" in text
    for secret in ("sparrow@example.com", "abcdef1234567890", "900123", "HX7"):
        assert secret not in text
    with pytest.raises(Refused):
        chat.save_for_claude()
    (tmp_path / "shared").mkdir()
    assert analyst.hand_over(tmp_path / "state/for-claude", tmp_path / "shared") == 1
    assert (tmp_path / "shared/latest.md").read_text() == text and not made.exists()
    assert (tmp_path / "shared/latest.md").stat().st_mode & 0o007 == 0


def test_plain_words_are_left_alone():
    words = "The roadmap shows 14 items for the local model, done since 31 December 2026."
    assert scrub(words) == words


def test_every_page_of_the_app_says_what_it_is_for():
    told = yaml.safe_load((ROOT / "config/pages.yaml").read_text())
    shown = {p.strip("/") for m, p in pages.APP_ROUTES if m == "GET" and "." not in p and not p.startswith("/api/")} - {""}
    assert shown | {"today", "areas", "area", "learn"} == set(told)
    assert "/chat.js" in (server.WEB / "app.html").read_text() and "/chat.js" in server.CHAT
    assert grouping.main is not None


def test_the_chat_puts_words_on_as_text():
    assert "innerHTML" not in (server.WEB / "chat.js").read_text()
