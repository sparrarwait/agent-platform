"""The weekly digest as a page, and the ratings it saves (B241)."""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from test_pages import PASSWORD, ask, roadmap, signed_in

from agent_platform.host import digest_page
from agent_platform.journal import Journal
from agent_platform.pages import server, signin
from agent_platform.pages.digest import MOST_EDITIONS, Digests
from agent_platform.pages.roadmap import Refused

ROOT = Path(__file__).resolve().parent.parent
READ = {"id": "read-1", "part": "read", "title": "<b>One</b>", "url": "https://latent.space/p/one/", "source": "Latent Space",
        "kind": "article", "published": "2026-12-26", "minutes": 5, "words": "Useful.", "subject": "local models"}
WORLD = {"id": "world-1", "part": "world", "words": "It happened.", "links": [["https://example.org/a", "The Paper"]]}
RATE = {"edition": "1", "story": "read-1", "said": "less", "why": "too basic"}


def write(journal, run="r1", stories=(READ, WORLD), actor=digest_page.NEWS):
    journal.append(actor, "news.digest", {"run": run, "text": "YOUR WEEK"})
    if stories:
        journal.append(actor, "news.stories", {"run": run, "week": "Quiet.", "prices": ["Oracle"], "notes": [], "stories": list(stories)})


@pytest.fixture
def digests(tmp_path):
    with Journal(tmp_path / "journal.db") as journal:
        write(journal)
    assert digest_page.main(["--journal", str(tmp_path / "journal.db"), "--out", str(tmp_path / "digests.json")]) == 0
    return Digests(tmp_path / "digests.json", tmp_path / "ratings.json", lambda: datetime(2026, 12, 27, tzinfo=UTC))


def test_a_digest_goes_from_the_journal_to_the_page(tmp_path, digests):
    [edition] = digests.view()["editions"]
    assert edition["id"] == "1" and edition["week"] == "Quiet." and [s["id"] for s in edition["stories"]] == ["read-1", "world-1"]
    assert edition["stories"][0]["links"] == [["https://latent.space/p/one/", "<b>One</b>"]]
    with Journal(tmp_path / "journal.db") as journal:
        write(journal, "r2", None)  # an older digest, or one whose stories were not kept
        write(journal, "r3", [{**READ, "id": "../x"}])
        write(journal, "r4", actor="spiffe://platform/agent/ops")
        found = digest_page.editions(journal)
        assert [(e["text"], len(e["stories"])) for e in found] == [("YOUR WEEK", 0), ("YOUR WEEK", 0), ("YOUR WEEK", 2)]
        assert digest_page.put(found, tmp_path / "digests.json") and not digest_page.put(found, tmp_path / "digests.json")


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "https://a.b/\"><script>", "//a.b", "file:///etc", None, "https://a@b.c/"])
def test_an_address_that_is_not_a_web_page_is_left_out(url):
    assert digest_page._safe(url) == ""


def test_a_rating_is_one_answer_to_one_story_and_nothing_else(tmp_path, digests):
    digests.rate(RATE)
    assert digests.view()["ratings"] == {"1": {"read-1": {"said": "less", "why": "too basic"}}}
    digests.rate({**RATE, "said": "more", "why": None})
    again = Digests(digests.file, digests.path)
    assert again.view()["ratings"] == {"1": {"read-1": {"said": "more", "why": None}}}
    kept = json.loads(digests.path.read_text())["ratings"]["1"]["read-1"]
    assert (kept["source"], kept["subject"], kept["part"]) == ("Latent Space", "local models", "read")
    assert digests.path.stat().st_mode & 0o777 == 0o600
    for wrong in ({"edition": "2"}, {"edition": 1}, {"story": "read-2"}, {"story": ["read-1"]}, {"said": "love"}, {"said": ["less"]},
                  {"why": "my own words"}, {"said": "more"}, {"extra": 1}):
        with pytest.raises(Refused):
            digests.rate({**RATE, **wrong})
    assert again.view() == digests.view()
    digests.rate({**RATE, "said": None, "why": None})
    assert digests.view()["ratings"] == {"1": {}}


def test_old_ratings_make_way_in_the_end(digests):
    digests.ratings = {str(n): {"read-1": {"said": "fine"}} for n in range(1000, 1000 + MOST_EDITIONS)} | {"5": {"read-1": {"said": "fine"}}}
    digests.rate(RATE)
    assert len(digests.ratings) == MOST_EDITIONS and "5" not in digests.ratings and "1259" in digests.ratings


@pytest.mark.parametrize("text", ["{", "[]", '{"editions": {}}', '{"editions": [{}]}', '{"editions": [1]}'])
def test_a_missing_or_broken_file_leaves_the_rest_working(tmp_path, text):
    d = Digests(tmp_path / "digests.json", tmp_path / "ratings.json")
    assert d.view() == {"editions": [], "reasons": d.view()["reasons"], "broken": False, "ratings": {}}
    (tmp_path / "digests.json").write_text(text)
    assert d.view()["editions"] == []
    (tmp_path / "ratings.json").write_text(text)
    d = Digests(tmp_path / "digests.json", tmp_path / "ratings.json")
    assert d.view()["broken"]
    assert (tmp_path / "ratings.json").read_text() == text, "left for someone to mend"


def test_a_damaged_ratings_file_is_never_written_over(digests):
    digests.path.write_text("{")
    d = Digests(digests.file, digests.path)
    with pytest.raises(Refused, match="damaged"):
        d.rate(RATE)
    assert digests.path.read_text() == "{" and d.view()["editions"]


# --- over HTTP ---------------------------------------------------------------------------------


@pytest.fixture
def doors(tmp_path, digests):
    (tmp_path / "password.json").write_text(signin.make(PASSWORD))
    here = {"address": "127.0.0.1", "bind": 0}
    made = {"digest": server.DigestDoor(digests, signin.SignIn(tmp_path / "password.json"), **here),
            "roadmap": server.RoadmapDoor(roadmap(tmp_path), signin.SignIn(tmp_path / "password.json"), **here)}
    for door in made.values():
        threading.Thread(target=door.serve_forever, daemon=True).start()
    yield made
    for door in made.values():
        door.shutdown()
        door.server_close()


def test_the_digest_has_a_sign_in_of_its_own(doors):
    digest, other = doors["digest"], doors["roadmap"]
    assert "Useful" not in ask(digest, "GET", "/").text and ask(digest, "GET", "/api/digest").status == 401
    assert ask(digest, "POST", "/api/rate", RATE).status == 401
    mine, theirs = signed_in(digest), signed_in(other)
    assert mine.startswith("digest=") and theirs.startswith("roadmap=")
    value = mine.split("=", 1)[1]
    assert ask(other, "GET", "/api/roadmap", Cookie=f"{mine}; roadmap={value}").status == 401
    assert ask(digest, "GET", "/api/digest", Cookie=f"{theirs}; digest={theirs.split('=', 1)[1]}").status == 401
    both = f"{theirs}; {mine}"  # what a browser really sends
    assert json.loads(ask(digest, "GET", "/api/digest", Cookie=both).text)["editions"]
    assert ask(digest, "POST", "/api/rate", RATE, Cookie=both).status == 200
    assert ask(digest, "POST", "/api/rate", {**RATE, "why": "x"}, Cookie=both).status == 400
    assert ask(digest, "POST", "/api/change", {}, Cookie=both).status == 404


@pytest.mark.parametrize("origin", [None, "null", "http://localhost:8300", "http://localhost:8301", "https://example.com"])
def test_a_rating_from_any_other_page_is_refused(doors, digests, origin):
    door = doors["digest"]
    assert ask(door, "POST", "/api/rate", RATE, Cookie=signed_in(door), Origin=origin).status == 403
    assert digests.view()["ratings"] == {"1": {}}


def test_the_page_runs_only_its_own_script_and_shows_words_as_words():
    page, script = ((server.WEB / name).read_text() for name in ("digest.html", "digest.js"))
    assert "<script>" not in page and not re.search(r"\son\w+=|\sstyle=|<style", page) and not re.search(r"\bstyle=\"|eval\(", script)


def test_a_small_job_on_the_mac_brings_it_each_digest():
    plist = (ROOT / "mac/ansible/roles/pages/templates/digest-page.plist.j2").read_text()
    assert "agent_platform.host.digest_page" in plist and "{{ pages_dir }}/digest/digests.json" in plist and "{{ platform_user }}" in plist
    tasks = yaml.safe_load((ROOT / "mac/ansible/roles/pages/tasks/main.yml").read_text())
    assert any(t.get("vars", {}).get("daemon_name") == "digest-page" for t in tasks)
