"""The scouts' suggestions in the app (decision B385): gathered by code, placed by domain, and only a pick goes back."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_platform.host import suggestions as gathering
from agent_platform.journal import Journal
from agent_platform.pages.areas import Areas
from agent_platform.pages.roadmap import Refused, Roadmap
from agent_platform.pages.suggestions import Suggestions
from agent_platform.pages.today import Today

AT = datetime(2027, 1, 2, 12, 0, tzinfo=UTC).isoformat(timespec="microseconds")
WEB = Path(__file__).resolve().parents[1] / "src/agent_platform/pages/web"
EPICS = [{"id": "investing", "name": "Investing"}, {"id": "platform", "name": "Platform"}]
ITEMS = [{"id": "one", "kind": "new", "name": "One", "what": "w", "epic": "investing"}]
WORDS = "<img src=x onerror=alert(1)> Buy\x07 on Monday"


def gathered(tmp_path):
    def say(journal, actor, kind, payload):
        journal.append(f"spiffe://platform/agent/{actor}", kind, payload, at=AT)

    with Journal(tmp_path / "journal.db") as journal:
        idea = {"rule": WORDS, "why": "w" * 900, "source": "A blog", "url": "https://example.com/a"}
        say(journal, "crazy-dave", "crazy_dave.idea", idea)
        say(journal, "crazy-dave", "crazy_dave.idea", idea)  # the same one twice is one suggestion
        say(journal, "news", "crazy_dave.idea", {**idea, "rule": "Not his to say"})
        report = {"title": "Check the gateway", "why": "Why", "source": "A paper", "url": "https://example.com/b", "decision": "B9"}
        say(journal, "architecture-scout", "architecture_scout.report",
            {"suggestions": [{**report, "verdict": "add"}, {**report, "title": "Have it", "verdict": "already"}]})
        say(journal, "model-scout", "model_scout.report", {"candidates": [
            {"model": "hub/Small-4bit", "picked": True, "why": "Fits", "url": "https://example.com/m"},
            {"model": "hub/Other", "picked": False, "why": "", "url": "https://example.com/o"}]})
        return gathering.gather(journal)


def app(tmp_path):
    found = gathered(tmp_path)
    (tmp_path / "suggestions.json").write_text(__import__("json").dumps(found))
    roadmap = Roadmap(ITEMS, tmp_path / "roadmap.json", epics=EPICS)
    held = [{"id": "investing", "name": "Investing", "scouts": [{"agent": "crazy-dave", "name": "Crazy Dave"},
                                                                {"agent": "architecture-scout", "name": "AI scout"}], "decisions": []},
            {"id": "platform", "name": "Platform", "scouts": [], "decisions": ["B9"]}]
    (tmp_path / "areas.json").write_text(__import__("json").dumps(held))
    suggestions = Suggestions(tmp_path / "suggestions.json", tmp_path / "decided.json", roadmap)
    return Areas(tmp_path / "areas.json", roadmap, suggestions), roadmap


def test_code_gathers_what_each_scout_wrote_and_nothing_else(tmp_path):
    found = gathered(tmp_path)
    assert [s["title"] for s in found] == [WORDS, "Check the gateway", "Try the model Small-4bit"]
    assert len(found[0]["why"]) == 500 and found[0]["date"] == "2027-01-02"


def test_each_shows_in_the_domain_it_is_about_and_is_counted(tmp_path):
    areas, _ = app(tmp_path)
    shown = {a["id"]: [s["title"] for s in a["suggestions"]] for a in areas.view()["areas"]}
    # The model scout has no area among these two, so its suggestion isn't placed or counted.
    assert shown == {"investing": [WORDS], "platform": ["Check the gateway"]}
    today = Today(tmp_path / "none.json", lambda: 1, suggested=lambda: len(areas.placed())).view()
    card = next(c for c in today["cards"] if c["title"] == "Waiting for you")
    assert today["waiting"] == 3 and card["note"] == "1 email and 2 suggestions" and card["go"] == "/mail"


def test_explore_adds_one_idea_and_not_now_hides_it(tmp_path):
    areas, roadmap = app(tmp_path)
    first, second = [s["id"] for a in areas.view()["areas"] for s in a["suggestions"]]
    assert areas.decide({"id": first, "say": "explore"})["said"] == "Added to your roadmap"
    added = next(i for i in roadmap.view()["items"].values() if "Buy on Monday" in i["name"])
    assert "From A blog, 2027-01-02. https://example.com/a" in added["what"] and len(added["what"]) <= 400
    assert roadmap.view()["epic_of"][added["id"]] == "investing"
    areas.decide({"id": second, "say": "not-now"})
    assert not areas.placed() and len(roadmap.view()["order"]) == 2


@pytest.mark.parametrize("asked", [{"id": "s-000000000000", "say": "explore"}, {"id": None, "say": "explore"},
                                   {"say": "explore"}, {"id": "ID", "say": "drop"},
                                   {"id": "ID", "say": "explore", "name": "My own words", "epic": "platform"}])
def test_the_page_can_say_only_which_and_what(tmp_path, asked):
    areas, roadmap = app(tmp_path)
    if asked.get("id") == "ID":
        asked = {**asked, "id": areas.placed()[0][1]["id"]}
    with pytest.raises(Refused):
        areas.decide(asked)
    assert len(roadmap.view()["order"]) == 1


def test_strangers_words_go_on_the_page_as_text_only():
    script = (WEB / "areas.js").read_text()
    assert "innerHTML" not in script and "link(one." not in script and "/api/change" not in script


def test_a_scouts_map_is_shut_off_from_the_app():
    from agent_platform.pages import server

    policy = server.map_policy("<script>one()</script>")
    assert policy.startswith("sandbox allow-scripts") and "allow-same-origin" not in policy
    assert "default-src 'none'" in policy and "connect-src" not in policy and "frame-ancestors 'self'" in policy
    assert "script-src 'sha256-" in policy and "script-src 'unsafe-inline'" not in policy
    assert "allow-same-origin" not in (WEB / "maps.html").read_text()


def test_the_job_copies_a_finished_map_and_leaves_the_last_when_there_is_none(tmp_path):
    from agent_platform.host import today_page

    made, to = tmp_path / "AI field map.html", tmp_path / "field-map.html"
    today_page.copy(made, to)
    assert not to.exists()
    made.write_text("<p>a map</p>")
    today_page.copy(made, to)
    made.unlink()
    today_page.copy(made, to)
    assert to.read_text() == "<p>a map</p>"
