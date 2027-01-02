"""The Analyse button, from the page to the Mac's model and back (decision B269)."""

from __future__ import annotations

import hashlib
import json
import plistlib
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from test_ops_agent import FakeAppliance

from agent_platform import context
from agent_platform.agents.analyst import __main__ as entry
from agent_platform.agents.analyst import jobs
from agent_platform.agents.appliance import ApplianceError
from agent_platform.evals import analyse as evals
from agent_platform.host import analyst as host
from agent_platform.identity.registry import load
from agent_platform.journal import Journal
from agent_platform.pages import analyse, explainers, feedback
from agent_platform.pages import roadmap as roadmap_module
from agent_platform.pages.asks import MOST_WAITING, Asks
from agent_platform.pages.roadmap import Refused, Roadmap

ROOT = Path(__file__).resolve().parent.parent
ME = load().agents["analyst"]
LIMITS = context.load()
NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
SECRET = "Move my pension into tulips"


@pytest.fixture(autouse=True)
def judging(monkeypatch):
    """The Analyse button is off (B274). Its path is still tested, with it on."""
    monkeypatch.setattr(roadmap_module, "JUDGING", True)
ITEMS = [
    {"id": "one", "kind": "new", "name": "One", "what": "The first"},
    {"id": "old", "kind": "new", "name": "Old", "done": "2026-12-24"},
    {"id": "gate", "kind": "gate", "name": "Gate"},
    {"id": "later", "kind": "new", "name": "Later", "parked": "Not yet"},
    {"id": "gone", "kind": "new", "name": "Gone"},
]
SAME = [{"yes": False}, {"item": "one"}, {"relation": "same"}]


class World(FakeAppliance):
    """The gateway, with a model that gives these answers in turn."""

    def __init__(self, *answers) -> None:
        super().__init__()
        self.replies = list(answers)

    def chat(self, body):
        self._up("local")
        self.bodies.append(body)
        answer = self.replies.pop(0)
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return {"choices": [{"message": {"content": "hm</think>" + text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20}}


@pytest.fixture
def mac(tmp_path):
    return Mac(tmp_path)


class Mac:
    """The page, the job between, the agent and the journal, with only the containers left out."""

    def __init__(self, tmp: Path) -> None:
        for folder in ("state", "analyses", "agents/analyst/ask", "agents/analyst/answer"):
            (tmp / folder).mkdir(parents=True)
        self.tmp, self.now, self.on, self.world = tmp, NOW, False, World(*SAME)
        self.desk = host.Desk(tmp / "state/asks", tmp / "agents/analyst", tmp / "analyses.jsonl", tmp / "analyses/analyses.json")
        self.desk.show(True)
        self.journal = Journal(tmp / "journal.db")
        self.roadmap = Roadmap(ITEMS, tmp / "state/roadmap.json", lambda: self.now,
                               asks=Asks(self.desk.asks, self.desk.page))
        self.do("drop", id="gone", why="")

    def do(self, change, **rest):
        return self.roadmap.change({"do": change, "rev": self.roadmap.view()["rev"], **rest})["said"]

    def idea(self, name="An idea", what="More words") -> str:
        before = set(self.roadmap.view()["order"])
        self.do("add", name=name, what=what, kind="new", before=None, epic="")
        [new] = set(self.roadmap.view()["order"]) - before
        return new

    def agent(self) -> int:
        """What the container does, with the gateway's journal copied into the real one."""
        folder = self.desk.agent
        try:
            jobs.Analyst(self.world, LIMITS, ROOT / "prompts", lambda: self.now, lambda _: None, 1).run(
                json.loads((folder / "ask" / jobs.ASK).read_text()), folder / "answer" / jobs.ANSWER)
        except ApplianceError:
            return 1
        finally:
            for event in self.world.journal:
                self.journal.append(host.ACTOR, event["kind"], event["payload"])
            self.world.journal = []
        return 0

    def work(self, start=None):
        return host.work(self.desk, self.journal, lambda: self.on, start or self.agent, lambda: "org/weights", lambda: self.now)

    def shown(self, idea):
        return self.roadmap.view()["analyse"]["answers"].get(idea)


# --- the whole way ---------------------------------------------------------------------------------------


def test_a_press_brings_back_an_answer(mac):
    new = mac.idea()
    assert mac.do("analyse", id=new) == "Asked the Mac's model about “An idea”"
    assert list(mac.roadmap.view()["analyse"]["waiting"]) == [new]
    assert mac.work() == (0, "1 answered")
    view = mac.roadmap.view()["analyse"]
    assert view["waiting"] == {} and view["answers"][new] == {
        "at": NOW.isoformat(timespec="seconds"), "idea": "An idea. More words", "verdict": "have", "item": "one", "called": "One",
        "why": "Covered by One."}
    assert not list((mac.desk.agent / "ask").iterdir()) and not list((mac.desk.agent / "answer").iterdir())
    assert mac.work() == (0, "")


def test_the_model_sees_the_roadmap_without_the_idea_itself_gates_or_what_was_dropped(mac):
    mac.do("analyse", id=mac.idea())
    [(_, ask)] = mac.desk.waiting()
    assert [(i["id"], i["built"], i["parked"]) for i in ask["items"]] == [("one", False, False), ("old", True, False), ("later", False, True)]


def test_an_answer_changes_nothing_on_the_roadmap(mac):
    new = mac.idea()
    before = {k: v for k, v in mac.roadmap.data.items() if k not in ("rev", "log")}
    mac.do("analyse", id=new)
    mac.work()
    assert {k: v for k, v in mac.roadmap.data.items() if k not in ("rev", "log")} == before
    assert mac.do("undo") == "Undid: Added “An idea”", "there is no step to undo for a question"
    script = (ROOT / "src/agent_platform/pages/web/roadmap.js").read_text()
    assert "A first opinion from a small model, so check it. Nothing on the roadmap has changed." in script
    assert "E(a.why)" in script and "a.item" not in script


def test_everything_a_later_review_needs_is_kept(mac):
    new = mac.idea()
    for _ in range(2):
        mac.world = World(*SAME)
        mac.do("analyse", id=new)
        mac.work()
    first, second = map(json.loads, mac.desk.kept.read_text().splitlines())
    assert first["ask"]["idea"] == "An idea. More words" and len(first["ask"]["items"]) == 3 and first["model"] == "org/weights"
    assert [(r["question"], r["thinking"]) for r in first["answer"]["replies"]] == [("money", True), ("closest", True), ("relation", True)]
    assert first["answer"]["replies"][1]["text"] == 'hm</think>{"item": "one"}', "with its reasoning"
    assert set(first["answer"]["prompts"]) == set(analyse.QUESTIONS) and first["ask"]["run"] != second["ask"]["run"]
    assert mac.desk.kept.stat().st_mode & 0o077 == 0


# --- the page ---------------------------------------------------------------------------------------------


def test_only_an_idea_of_chriss_own_can_be_asked_about_and_once_at_a_time(mac):
    new = mac.idea()
    with pytest.raises(Refused, match="isn't there"):
        mac.do("analyse", id="one")
    mac.do("analyse", id=new)
    with pytest.raises(Refused, match="already looking"):
        mac.do("analyse", id=new)
    mac.do("park", id=(other := mac.idea("Two")), why="")
    with pytest.raises(Refused, match="Bring the idea back"):
        mac.do("analyse", id=other)


def test_only_a_few_questions_can_wait(mac):
    for n in range(MOST_WAITING):
        mac.do("analyse", id=mac.idea(f"Idea {n}"))
    with pytest.raises(Refused, match="waiting already"):
        mac.do("analyse", id=mac.idea("One more"))


def test_there_is_no_button_until_something_can_answer(mac, tmp_path):
    new = mac.idea()
    mac.desk.show(False)
    assert mac.roadmap.view()["analyse"]["ready"] is False
    with pytest.raises(Refused, match="Nothing on the Mac"):
        mac.do("analyse", id=new)
    for broken in ("", "[]", "{}", '{"ready": true, "answers": 3}'):
        mac.desk.page.write_text(broken)
        assert mac.roadmap.view()["analyse"]["ready"] is False
    assert Roadmap(ITEMS, tmp_path / "r.json").view()["analyse"]["ready"] is False


# --- the agent --------------------------------------------------------------------------------------------


def test_it_reaches_no_site_and_writes_only_its_own_journal():
    assert (ME.egress, ME.services, ME.broker, ME.claude_budget_usd_month, ME.permission_level) == ((), ("journal-own",), False, 1, 1)
    assert LIMITS.agents["analyst"].input_tokens["claude"] == 6000


def test_the_reasoning_fits_the_window_beside_the_longest_question():
    room = analyse.body("s", "u")["max_tokens"]
    assert LIMITS.agents["analyst"].input_tokens["local"] + room <= LIMITS.windows["local"]
    assert LIMITS.agents["analyst"].thinking_tokens == analyse.THINKING_TOKENS
    assert LIMITS.agents["analyst"].max_turns == max(2 * len(analyse.QUESTIONS), explainers.TRIES * explainers.MOST_POINTS + 1)


def test_a_question_goes_to_the_model_word_for_word_as_tested(mac):
    """The harness's score is for these words, so the agent may not add to them."""
    mac.do("analyse", id=mac.idea())
    [(_, ask)] = mac.desk.waiting()
    mac.work()
    tested = World(*SAME)
    analyse.analyse(tested.chat, analyse.load_prompts(ROOT / "prompts/roadmap"), ask["idea"], ask["items"], [])
    assert mac.world.bodies == tested.bodies and len(tested.bodies) == 3


def test_the_journal_never_holds_the_words_of_an_idea(mac, capsys):
    mac.world = World({"yes": True})
    mac.do("analyse", id=mac.idea(SECRET, SECRET))
    _, line = mac.work()
    events = list(mac.journal.events())
    assert {e.kind for e in events} == {"analyst.local_call", jobs.ANALYSIS}
    assert "tulips" not in str([e.payload for e in events]) + line + capsys.readouterr().out
    assert [e.payload["verdict"] for e in events if e.kind == jobs.ANALYSIS] == ["not_now"]


def test_an_answer_nobody_can_use_is_shown_as_no_answer(mac):
    mac.world = World("hm", "hm")
    new = mac.idea()
    mac.do("analyse", id=new)
    assert mac.work() == (0, "1 answered")
    assert mac.shown(new)["verdict"] == "none" and "other words" in mac.shown(new)["why"]


def test_a_roadmap_too_long_for_the_model_is_never_cut_to_fit(mac):
    mac.world.tokens = 6000
    new = mac.idea()
    mac.do("analyse", id=new)
    mac.work()
    assert mac.world.bodies == [] and "too long" in mac.shown(new)["why"]


def test_it_does_nothing_while_it_is_switched_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(entry.registry, "load", lambda _: replace(load(), agents={"analyst": replace(ME, live=False)}))
    monkeypatch.setattr(entry, "Appliance", lambda _: pytest.fail("it started"))
    assert entry.main(["--config", str(tmp_path)]) == 1
    assert "switched off" in capsys.readouterr().err


# --- the job between them -----------------------------------------------------------------------------------


@pytest.mark.parametrize("change", [
    {"extra": 1}, {"run": "../../x"}, {"id": "A b"}, {"at": "2026-12-26T15:00:00"}, {"at": "soon"}, {"idea": 3}, {"items": []},
    {"items": [{"id": "one"}]}, {"items": [{"id": "x y", "name": "n", "what": "", "built": True, "parked": False}]},
])
def test_a_question_the_page_did_not_make_is_thrown_away(mac, change):
    mac.do("analyse", id=mac.idea())
    [(path, ask)] = mac.desk.waiting()
    path.write_text(json.dumps(ask | change))
    assert mac.work(lambda: pytest.fail("it started")) == (0, "") and not path.exists()


def test_an_answer_the_journal_does_not_have_is_not_shown(mac):
    new = mac.idea()
    mac.do("analyse", id=new)

    def tampered():
        mac.agent()
        given = mac.desk.agent / "answer" / jobs.ANSWER
        given.write_text(given.read_text().replace("Covered by", "Forget about"))
        return 0

    assert mac.work(tampered) == (1, f"{host.FAILED} (exit code 0)")
    assert mac.shown(new) is None and new in mac.roadmap.view()["analyse"]["waiting"]


@pytest.mark.parametrize("change", [{"verdict": "sell"}, {"item": "made-up"}, {"why": "x" * 301}, {"run": "a" * 12}, {"more": 1}])
def test_an_answer_in_the_wrong_form_is_not_shown(mac, change):

    new = mac.idea()
    mac.do("analyse", id=new)

    def wrong():
        mac.agent()
        given = mac.desk.agent / "answer" / jobs.ANSWER
        given.write_text(json.dumps(json.loads(given.read_text()) | change))
        run = mac.desk.waiting()[0][1]["run"]
        mac.journal.append(host.ACTOR, jobs.ANALYSIS, {"run": run, "sha256": hashlib.sha256(given.read_bytes()).hexdigest()})
        return 0

    assert mac.work(wrong)[0] == 1 and mac.shown(new) is None


def test_a_question_waits_for_the_kill_switch_and_then_gives_up(mac):
    new = mac.idea()
    mac.do("analyse", id=new)
    mac.on = True
    never = lambda: pytest.fail("it started")  # noqa: E731
    assert mac.work(never) == (0, "the kill switch is on, so the question waits")
    mac.now += host.PATIENCE + timedelta(minutes=1)
    assert mac.work(never) == (0, "1 answered")
    assert mac.shown(new)["verdict"] == "none" and mac.roadmap.view()["analyse"]["waiting"] == {}


def test_a_model_that_is_away_leaves_the_question_for_the_next_try(mac):
    new = mac.idea()
    mac.do("analyse", id=new)
    mac.world.down = {"local"}
    assert mac.work() == (1, f"{host.FAILED} (exit code 1)")
    mac.world.down = set()
    assert mac.work() == (0, "1 answered") and mac.shown(new)["verdict"] == "have"


def test_the_mac_tells_the_page_when_the_agent_is_off(tmp_path, monkeypatch):
    monkeypatch.setattr(host.registry, "load", lambda _: replace(load(), agents={"analyst": replace(ME, live=False)}))
    monkeypatch.setattr(host, "start_container", lambda *_: pytest.fail("it started"))
    args = [x for n in ("registry", "journal", "killswitch", "agents-dir", "asks", "kept", "page") for x in (f"--{n}", str(tmp_path / n))]
    assert host.main(args) == 0 and json.loads((tmp_path / "page").read_text()) == {"ready": False, "answers": {}, "chat": {}}


def test_neither_container_can_see_the_others_folders():
    services = yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]
    agent = services["analyst"]
    assert {k: v for k, v in agent.items() if k not in ("command", "volumes", "profiles")} == \
           {k: v for k, v in services["crazy-dave"].items() if k not in ("command", "volumes", "profiles")}, "locked down like the others"
    assert agent["profiles"] == ["asked"], "nothing else starts it"
    assert agent["volumes"] == ["./runtime:/agent:ro", "./analyst/identity/request:/identity/request",
                                "./analyst/identity/issued:/identity/issued:ro", "./analyst/ask:/ask:ro", "./analyst/answer:/answer"]
    page = yaml.safe_load((ROOT / "mac/pages/compose.yaml").read_text())["services"]["pages"]
    assert not any("agents" in v or "analyst" in v or "kept" in v for v in page["volumes"])


def test_launchd_starts_it_when_the_page_leaves_a_question():
    text = (ROOT / "mac/ansible/roles/pages/templates/analyst.plist.j2").read_text()
    plist = plistlib.loads(re.sub(r"\{\{ ?(.*?) ?\}\}", r"\1", text).encode())
    assert plist["WatchPaths"] == ["pages_dir/state/asks", "pages_dir/state/for-claude"] and plist["StartInterval"] == 300 and plist["UserName"] == "platform_user"
    args = plist["ProgramArguments"]
    given = {a: args[i + 1] for i, a in enumerate(args) if a.startswith("--")}
    assert given["--asks"] == "pages_dir/state/asks" and given["--page"] == "pages_dir/analyses/analyses.json"
    assert given["--kept"] == "pages_dir/analyses-kept/analyses.jsonl" and args[4] == "agent_platform.host.analyst"
    made = (ROOT / "mac/ansible/roles/pages/tasks/main.yml").read_text()
    assert all(f"path: {folder}, mode: \"0700\"" in made for folder in ("state/asks", "analyses", "analyses-kept"))


def test_the_harness_can_test_it_on_the_whole_of_todays_roadmap():
    short, full = evals.load(ROOT / "config/analyse-eval.yaml"), evals.load(ROOT / "config/analyse-eval.yaml", ROOT / "roadmap/items.yaml")
    assert [c.id for c in short] == [c.id for c in full] and len(full[0].items) > 3 * len(short[0].items)
    assert full[0].items[:len(short[0].items)] == short[0].items


# --- comments on the learning area (B328) --------------------------------------------------------

LEARNING = {"pages": {"map": "The map"}, "ideas": [
    {"id": "idea-0", "name": "Containers", "what": "A sealed box a program runs in."},
    {"id": "idea-1", "name": "Trajectory", "what": "The steps an agent took."}]}
COMMENT = "I want to see how the steps an agent took are judged"


def commented(mac, *answers):
    mac.roadmap.learning = LEARNING
    mac.world.replies = list(answers)
    mac.do("comment", page="map", words=COMMENT)
    [(_, ask)] = mac.desk.waiting()
    return ask


def answered(mac, ask):
    out = mac.tmp / "agents/analyst/answer" / jobs.ANSWER
    jobs.Analyst(mac.world, LIMITS, ROOT / "prompts").run(ask, out)
    return host.read_answer(out, ask, mac.journal)


def test_a_comment_reaches_the_model_and_its_suggestions_reach_the_page(mac, monkeypatch):
    ask = commented(mac, {"related": ["idea-1", "made-up"], "missed": ["Scoring a path"], "change": "Add a part on judging."})
    assert ask["page"] == "The map" and ask["items"][0]["id"] == "idea-1"
    monkeypatch.setattr(mac.world, "record", lambda kind, payload, **_: mac.journal.append(host.ACTOR, kind, payload),
                        raising=False)
    answer = answered(mac, ask)
    assert answer["verdict"] == jobs.COMMENT and answer["said"] == ["idea-1", "Scoring a path"]
    mac.desk.file(ask, answer, "model")
    mac.desk.show(True)
    shown = mac.roadmap.view()["analyse"]["answers"][ask["id"]]
    assert shown["related"] == ["idea-1"] and shown["missed"] == ["Scoring a path"] and shown["why"] == "Add a part on judging."


def test_the_model_being_no_use_says_so_and_the_comment_is_kept(mac):
    ask = commented(mac, "nothing useful", "still nothing")
    out = mac.tmp / "agents/analyst/answer" / jobs.ANSWER
    jobs.Analyst(mac.world, LIMITS, ROOT / "prompts").run(ask, out)
    assert json.loads(out.read_text())["verdict"] == jobs.NO_VERDICT
    assert [c["words"] for c in mac.roadmap.view()["feedback"]["comments"].values()] == [COMMENT]


def test_a_comment_is_checked_and_can_be_removed_and_undone(mac):
    mac.roadmap.learning = LEARNING
    for page, words in (("nowhere", "x"), ("map", "  "), ("map", "x" * (feedback.MOST_WORDS + 1))):
        with pytest.raises(Refused):
            mac.do("comment", page=page, words=words)
    mac.desk.show(False)  # nothing to answer: the comment is still kept
    mac.do("comment", page="map", words="Keep me")
    [key] = mac.roadmap.view()["feedback"]["comments"]
    assert not mac.desk.waiting()
    mac.do("remove-comment", id=key)
    mac.do("undo")
    assert key in mac.roadmap.view()["feedback"]["comments"]


def test_the_analyse_button_stays_off(mac, monkeypatch):
    monkeypatch.setattr(roadmap_module, "JUDGING", False)
    assert not mac.roadmap.view()["analyse"]["ready"] and mac.roadmap.view()["feedback"]["ready"]
    mac.do("add", name="An idea", what="", kind="new", before=None, epic="")
    with pytest.raises(Refused):
        mac.do("analyse", id=next(i for i in mac.roadmap.view()["order"] if i.startswith("own-")))


def test_the_harness_asks_the_question_the_agent_asks():
    """The cases are only worth running if they hold the very instructions the agent sends."""
    suite = yaml.safe_load((ROOT / "config/evals/learning-comments.yaml").read_text())
    assert suite["system"] == (ROOT / "prompts/roadmap/feedback.md").read_text()
    assert suite["max_tokens"] == feedback.MOST_TOKENS
    assert all(c["prompt"].startswith("Page: ") and "\n\nThe comment:\n" in c["prompt"] for c in suite["cases"])


# --- explanations written from memory ------------------------------------------------------------

EXPLAINERS = {"pages": {"identity": "Identity"}, "ideas": [], "explainers": [{
    "id": "passes", "name": "Passes", "ask": "Explain passes.", "points": [
        {"id": "short", "idea": "x", "name": "Short", "says": "They run out quickly.", "page": "identity", "at": "Here"},
        {"id": "named", "idea": "x", "name": "Named", "says": "They carry a name.", "page": "identity", "at": "There"}]}]}
WORDS = "A pass only lasts an hour, so a stolen one is soon no use."


def says(mark, quote=""):
    return {"quote": quote, "mark": mark}


def claude(short, named, comment="Work on names."):
    """What Claude sends back, each mark as (mark, quote, why)."""
    keys = ("mark", "quote", "why")
    return {"comment": comment, "marks": [{"id": "short", **dict(zip(keys, short, strict=True))},
                                          {"id": "named", **dict(zip(keys, named, strict=True))}]}


class Both(World):
    """The gateway with both models behind it. With no reply for Claude, the gateway refuses it."""

    checks: list = []

    def chat(self, body):
        if body["model"] == "local":
            return super().chat(body)
        if not self.checks:
            raise ApplianceError("refused", 403)
        self.asked_claude = body
        return {"choices": [{"message": {"content": json.dumps(self.checks.pop(0))}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 300}}


def explained(mac, *answers, check=None, words=WORDS):
    mac.roadmap.learning = EXPLAINERS
    mac.world = Both(*answers)
    mac.world.checks = [check] if check else []
    mac.do("explain", topic="passes", words=words)
    assert mac.work() == (0, "1 answered")
    return mac.roadmap.view()["explain"][0]


def test_claude_marks_after_the_macs_model_and_its_mark_stands(mac):
    mac.roadmap.learning = EXPLAINERS
    [before] = mac.roadmap.view()["explain"]
    assert before["points"] == [] and before["total"] == 2, "the points stay hidden until a first try"
    topic = explained(mac, says("covered", "only lasts an HOUR"), says("covered", "a stolen one is soon"),
                      check=claude(("covered", "only lasts an hour", ""), ("missed", "", "Nothing about a name.")))
    [mine] = topic["tries"]
    assert mine["marks"]["short"] == {"mark": "covered", "by": "claude", "quote": "only lasts an hour", "why": "", "local": "covered", "counts": True}
    assert mine["marks"]["named"]["mark"] == "missed" and mine["marks"]["named"]["local"] == "covered"
    assert list(topic["ticked"]) == ["short"] and mine["covered"] == 1 and mine["checked"]
    assert mac.roadmap.view()["analyse"]["answers"][mine["id"]]["why"] == "Work on names."
    sent = json.dumps(mac.world.asked_claude)
    assert "They carry a name." in sent and WORDS in sent and "a stolen one is soon\\\"" not in sent, "Claude isn't shown the other marks"
    asked = [b["messages"][1]["content"] for b in mac.world.bodies]
    assert len(asked) == 2 and "They run out quickly." in asked[0] and "They carry a name." not in asked[0]
    told = json.dumps([e.payload for e in mac.journal.events()])
    assert WORDS not in told and "a stolen one" not in told and "Work on names" not in told
    kept = json.loads(mac.desk.kept.read_text().splitlines()[-1])
    assert kept["ask"]["idea"] == WORDS and kept["answer"]["said"][1]["claude"] == "missed", "both marks are kept with the words"


def test_without_claude_the_macs_marks_show_and_tick_nothing(mac):
    topic = explained(mac, says("covered", "only lasts an hour"), says("missed"))
    [mine] = topic["tries"]
    assert mine["marks"]["short"]["by"] == "local" and topic["ticked"] == {} and not mine["checked"]
    assert mac.roadmap.view()["standing"]["points"] == 0
    mac.world.replies = [says("covered", "only lasts an hour"), says("missed")]
    mac.world.checks = [claude(("covered", "only lasts an hour", ""), ("missed", "", "No."))]
    mac.do("check", id=mine["id"])
    assert mac.work() == (0, "1 answered")
    assert list(mac.roadmap.view()["explain"][0]["ticked"]) == ["short"]
    with pytest.raises(Refused):
        mac.do("check", id=mine["id"])


def test_a_mistake_goes_with_the_next_question_and_isnt_then_counted_for_the_same_words(mac):
    explained(mac, says("missed"), says("covered", "a stolen one is soon"),
              check=claude(("covered", "only lasts an hour", ""), ("missed", "", "No.")))
    assert mac.roadmap.view()["standing"]["right"] == 0 and mac.roadmap.view()["standing"]["false_ticks"] == 1
    mac.now += timedelta(minutes=5)
    explained(mac, says("covered", "only lasts an hour"), says("missed"),
              check=claude(("covered", "only lasts an hour", ""), ("missed", "", "No.")))
    first, second = (b["messages"][1]["content"] for b in mac.world.bodies)
    assert first.endswith('the right mark for this point:\n- "only lasts an hour": covered')
    assert second.endswith('the right mark for this point:\n- "a stolen one is soon": missed')
    assert mac.roadmap.view()["standing"]["points"] == 2, "it was told those answers, so they prove nothing"


def history(right, false_ticks, missed, model="qwen"):
    """Tries and answers with this many points of each kind, one a try, all marked by both."""
    tries, answers = {}, {}
    kinds = [("covered", "covered")] * right + [("covered", "missed")] * false_ticks + [("missed", "covered")] * missed
    for n, (local, final) in enumerate(kinds):
        key = f"try-{n}"
        tries[key] = {"topic": "passes", "words": f"words {n}", "at": f"2026-12-30T{n // 60:02}:{n % 60:02}:00+00:00", "yours": {}}
        answers[key] = {"model": model, "marks": [{"id": "short", "mark": local, "quote": f"one two three {n}", "claude": final,
                                                   "claude_quote": f"four five six {n}", "why": ""}]}
    return tries, answers


@pytest.mark.parametrize(("kinds", "alone"), [((95, 2, 3), True), ((94, 2, 4), False), ((97, 3, 0), False), ((99, 0, 0), False)])
def test_the_macs_model_marks_alone_only_past_the_bar(kinds, alone):
    assert explainers.standing(explainers.pairs(*history(*kinds)))["alone"] is alone


def test_the_owners_mark_beats_claudes_and_a_new_model_starts_again():
    tries, answers = history(100, 0, 0)
    for key in list(tries)[:6]:
        tries[key]["yours"] = {"short": "missed"}
    assert explainers.standing(explainers.pairs(tries, answers))["false_ticks"] == 6
    answers["try-99"]["model"] = "another"
    assert explainers.standing(explainers.pairs(tries, answers))["points"] == 1


def test_once_it_is_good_enough_claude_checks_only_a_sample(mac, monkeypatch):
    mac.roadmap.learning = EXPLAINERS
    good = {**explainers.standing([]), "alone": True}
    monkeypatch.setattr(explainers, "standing", lambda found: good)
    for sampled in (False, True):
        monkeypatch.setattr(roadmap_module, "_sampled", lambda sampled=sampled: sampled)
        mac.do("explain", topic="passes", words=WORDS)
        [(path, ask)] = mac.desk.waiting()
        assert ask["claude"] is sampled
        path.unlink()
    assert list(explained(mac, says("covered", "only lasts an hour"), says("missed"))["ticked"]) == ["short"]


def test_a_check_with_a_point_left_out_or_a_made_up_quote_isnt_taken_as_it_came():
    points = [{"id": "short"}, {"id": "named"}]
    whole = claude(("covered", "words that are not there", ""), ("missed", "", "No."))
    marks, comment = explainers.read_check(json.dumps(whole), WORDS, points)
    assert marks["short"]["mark"] == "unsure" and comment == "Work on names."
    for bad in ("nothing", json.dumps({**whole, "marks": whole["marks"][:1]}), json.dumps({"marks": whole["marks"]})):
        with pytest.raises(analyse.Unusable):
            explainers.read_check(bad, WORDS, points)


def test_a_covered_point_needs_the_owners_own_words(mac):
    topic = explained(mac, says("covered", "passes are renewed every morning"), says("covered", "A pass"))
    assert [m["mark"] for m in topic["tries"][0]["marks"].values()] == ["unsure", "unsure"]


def test_a_point_the_model_makes_a_mess_of_is_unsure_and_the_rest_go_on(mac):
    topic = explained(mac, "nonsense", says("perhaps"), says("missed"))
    assert [m["mark"] for m in topic["tries"][0]["marks"].values()] == ["unsure", "missed"]


def test_the_owner_can_overrule_a_mark_and_undo_it(mac):
    topic = explained(mac, says("covered", "only lasts an hour"), says("missed"),
                      check=claude(("covered", "only lasts an hour", ""), ("missed", "", "No.")))
    key = topic["tries"][0]["id"]
    mac.do("mark", id=key, point="named", mark="covered")
    assert mac.roadmap.view()["explain"][0]["done"]
    mac.do("undo")
    assert not mac.roadmap.view()["explain"][0]["done"]


def test_an_explanation_is_kept_with_nobody_to_mark_it_and_bad_orders_are_refused(mac):
    mac.roadmap.learning = EXPLAINERS
    mac.desk.show(False)
    mac.do("explain", topic="passes", words=WORDS)
    assert not mac.desk.waiting()
    [mine] = mac.roadmap.view()["explain"][0]["tries"]
    for order in ({"topic": "nothing", "words": "x"}, {"topic": "passes", "words": " "},
                  {"topic": "passes", "words": "x" * (explainers.MOST_WORDS + 1)}):
        with pytest.raises(Refused):
            mac.do("explain", **order)
    for change, rest in (("mark", {"point": "short", "mark": "unsure"}), ("mark", {"point": "nothing", "mark": "covered"})):
        with pytest.raises(Refused):
            mac.do(change, id=mine["id"], **rest)
    with pytest.raises(Refused):
        mac.do("check", id=mine["id"])
    mac.do("remove-try", id=mine["id"])
    assert mac.roadmap.view()["explain"][0]["tries"] == []


def test_marks_that_are_not_one_pair_for_each_point_are_refused():
    one = {"id": "short", "mark": "covered", "quote": "x", "claude": "", "claude_quote": "", "why": ""}
    assert explainers.good([one], {"short"})
    for bad in ([], [one, one], [{**one, "id": "other"}], [{**one, "mark": "yes"}], [{**one, "claude": "yes"}],
                [{**one, "quote": "x" * 301}], "short", [1]):
        assert not explainers.good(bad, {"short"})
    lesson = {"point": "short", "words": "x", "mark": "missed"}
    assert explainers.good_learned([lesson])
    for bad in ("x", [1], [{**lesson, "mark": "yes"}], [{**lesson, "words": "x" * 301}]):
        assert not explainers.good_learned(bad)
