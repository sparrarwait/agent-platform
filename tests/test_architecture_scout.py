"""The architecture scout: whom it follows, what it suggests, and the page it becomes (decisions B210 to B213).

Everyone and everything named here is made up.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import plistlib
import re
import urllib.parse
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from test_ops_agent import FakeAppliance

from agent_platform import context
from agent_platform.agents import one_run, reading
from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.architecture_scout import __main__ as entry
from agent_platform.agents.architecture_scout import advice, jobs, openalex, people, sources
from agent_platform.agents.architecture_scout.advice import Match, Rejected
from agent_platform.agents.architecture_scout.sources import Item
from agent_platform.agents.news import sources as blogs
from agent_platform.agents.web import SiteError
from agent_platform.home import build
from agent_platform.host import architecture_scout as host
from agent_platform.host import scout_page
from agent_platform.identity.registry import load
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
CONFIG = jobs.load_config(ROOT / "config" / "architecture-scout.yaml")
PROMPTS = ROOT / "prompts" / "architecture-scout"
NOW = datetime(2027, 1, 1, 10, 5, tzinfo=UTC)
TODAY = NOW.date()
SINCE = TODAY - jobs.MONTH
SURNAMES = "Alpha Bravo Charlie Delta Echo Foxtrot Golf Hotel India Juliet Kilo Lima".split()
CLAIM = "Agents that share one sandbox can be made to attack each other."
MATCHED = json.dumps({"part": "security", "match": "strong", "claim": CLAIM})
NONE = json.dumps({"part": "none", "match": "weak", "claim": "Nothing here for us."})


def ago(days):
    return (TODAY - timedelta(days=days)).isoformat()


# --- the web, as far as this agent can see it --------------------------------------------------------------


def author(number, name, org="Example Lab"):
    return {"author": {"id": f"https://openalex.org/A{number}", "display_name": name}, "institutions": [{"display_name": org}]}


def work(number, title, authors, days_ago=5, **more):
    return {"id": f"https://openalex.org/W{number}", "title": title, "publication_date": ago(days_ago),
            "doi": f"https://doi.org/10.48550/arXiv.2612.{number:05}", "authorships": authors, "referenced_works": [], **more}


def row(name, number, subject="Agents"):
    values = html.escape(json.dumps({"name": name}), quote=True)
    return (f'<tr id="pick-{number}" class="research-row" data-values="{values}"><td><small>Example Lab</small>'
            f'<span class="research-field">{subject}</span><a href="https://arxiv.org/abs/2601.{number:05}">P</a></td></tr>')


def speaker(name, title, company="Acme"):
    return {"name": name, "company": company, "sessions": [{"title": title, "description": "How we did it."}]}


def episode(title, days_ago=9, slug="one"):
    return f'<h3><a href="/p/{slug}/">{title}</a></h3><div class="post-meta"><time datetime="{ago(days_ago)}T09:00:00Z">'


def rss(*items):
    entries = "".join(f"<item><title>{t}</title><link>{u}</link><pubDate>{d}</pubDate><description>{html.escape(b)}</description></item>" for t, u, d, b in items)
    return f'<?xml version="1.0"?><rss><channel>{entries}</channel></rss>'


class FakeWeb:
    """Twelve researchers who all cite one paper, whose first author nobody put on a list."""

    def __init__(self):
        self.asked, self.broken = [], {}
        self.names = {n: f"Pat {s}" for n, s in enumerate(SURNAMES, 1)}
        self.own = {n: [work(n, f"Agents that plan, part {n}", [author(n, name)], referenced_works=["https://openalex.org/W900"])]
                    for n, name in self.names.items()}
        self.own[100] = [work(901, "Sandbox escapes by agents", [author(100, "Ada Example"), author(101, "Bo Sample")], 3),
                         work(902, "Attacks on potato crops", [author(100, "Ada Example"), author(777, "Someone Else")], 2)]
        self.own[101] = []
        self.shared = [work(900, "Prompt injection attacks on agents", [author(100, "Ada Example"), author(101, "Bo Sample")], 400,
                            locations=[{"source": {"display_name": "Neural Information Processing Systems", "type": "conference"}}])]
        self.speakers = [speaker("Eve Builder", "Sandboxing agents that write code")]
        self.episodes = episode("How to test agents — Gus Guest, Acme")
        self.feeds = {"deepmind": rss(("A safer agent", "https://deepmind.google/blog/safer/", "Mon, 28 Dec 2026 09:00:00 GMT", "Agents <b>checked</b>.")),
                      "thoughtworks": rss(("Tools for agents", "https://www.thoughtworks.com/insights/tools", "Wed Dec 23 00:00:00 UTC 2026", "Words.")),
                      "simonwillison": ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Prompt injection again</title>'
                                        '<link href="https://simonwillison.net/2026/Dec/20/again/#atom"/><published>2026-12-20T10:00:00Z</published>'
                                        '<content type="html">&lt;p&gt;It is &lt;a href="https://www.newplace.example/a?b=1"&gt;unsolved&lt;/a&gt;, '
                                        '&lt;a href="https://newplace.example/2"&gt;still&lt;/a&gt;. See &lt;a href="https://simonwillison.net/x"&gt;me'
                                        '&lt;/a&gt;, &lt;a href="https://tools.simonwillison.net/"&gt;mine&lt;/a&gt;, &lt;a href="https://10.0.0.1/"&gt;this&lt;/a&gt;.&lt;/p&gt;</content></entry></feed>'),
                      "owasp": rss(("Old news", "https://genai.owasp.org/old/", "Mon, 02 Mar 2026 09:00:00 GMT", "x"))}

    def __call__(self, url):
        self.asked.append(url)
        for part, exc in self.broken.items():
            if part in url:
                raise exc
        if "openalex" in url:
            return json.dumps(self.openalex(urllib.parse.unquote(url)))
        if "best/researchers" in url:
            return "".join(row(name, n) for n, name in self.names.items())
        if "podcasts" in url:
            return self.episodes if url.endswith("page=1") else ""
        if "llms.txt" in url:
            return ("| AI Engineer Test Fair | 2026-06-30 to 2026-07-02 | Here | <https://ai.engineer/testfair/2026> |\n"
                    "| AI Engineer Next | 2027-06-30 to 2027-07-02 | Here | <https://ai.engineer/next/2027> |\n")
        if "speakers.json" in url:
            return json.dumps({"speakers": self.speakers})
        if url.startswith("https://api.github.com/"):
            repo = url.split("/repos/")[1].split("/releases")[0]
            return json.dumps([{"published_at": "2026-12-20T09:00:00Z", "html_url": f"https://github.com/{repo}/releases/tag/v2", "draft": False,
                                "prerelease": False, "tag_name": "v2", "body": "Faster."}])
        if "langchain" in url:
            return rss()
        return next(page for site, page in self.feeds.items() if site in url)

    def openalex(self, url):
        works = {w["id"].rsplit("/", 1)[1]: w for w in [*self.shared, *(w for ws in self.own.values() for w in ws)]}
        if found := re.search(r"arXiv\.2601\.(\d+)", url):
            return {"id": "x", "authorships": [author(int(found[1]), self.names[int(found[1])])]}
        if found := re.search(r"authorships\.author\.id:A(\d+),", url):
            return {"results": self.own[int(found[1])]}
        ids = re.search(r"openalex:([AW\d|]+)", url)[1].split("|")
        if "/authors?" in url:
            return {"results": [{"id": f"https://openalex.org/{i}", "cited_by_count": 1000} for i in ids]}
        return {"results": [works[i] | {"abstract_inverted_index": {"Agents": [0], "attack": [1], "agents.": [2]}} for i in ids if i in works]}


@pytest.fixture
def world():
    appliance = FakeAppliance()
    appliance.now, appliance.web, appliance.verdicts = NOW, FakeWeb(), []
    appliance.answers["local"] = MATCHED
    chat = appliance.chat

    def answer(body):
        if body["model"] != "local":
            appliance.answers[body["model"]] = json.dumps({"suggestions": appliance.verdicts})
        return chat(body)
    appliance.chat = answer
    return appliance


def verdict(**change):
    return {"id": "S1", "verdict": "add", "decision": "B49", "title": "Give each agent its own sandbox",
            "why": "Agents that share a sandbox were made to attack each other.", "cost": "An evening. No money.", "risk": "low"} | change


def scout(world, **config):
    return jobs.Scout(world, world.web, replace(CONFIG, **config), context.load(), 1, ROOT / "prompts",
                      clock=lambda: world.now, log=lambda _: None, sleep=lambda _: None)


def mapped(world):
    run = world.kinds(jobs.REPORT)[-1]["run"]
    return {p["n"]: p for e in world.kinds(jobs.PEOPLE) if e["run"] == run for p in e["people"]}


# --- what the agent may do -----------------------------------------------------------------------------------


def registered():
    return yaml.safe_load((ROOT / "config/agents.yaml").read_text())["agents"]


def test_it_can_read_nine_sites_and_write_its_own_journal_and_nothing_more():
    [me] = [a for a in registered() if a["name"] == "architecture-scout"]
    addresses = [sources.RESEARCHERS, sources.PODCASTS, sources.EVENTS, sources.SPEAKERS, sources.RELEASES, openalex.API, blogs.LANGCHAIN, *sources.FEEDS.values()]
    assert {a.split("/")[2] for a in addresses} == set(me["egress"])
    assert (me["services"], me["broker"], me["claude_budget_usd_month"], me["permission_level"]) == (["journal-own"], False, 1, 1)


def test_the_sites_that_refuse_robots_are_not_on_the_list():
    [me] = [a for a in registered() if a["name"] == "architecture-scout"]
    for site in ("openai.com", "mistral.ai", "anthropic.com", "oracle.com", "substack.com", "youtube.com", "googleapis.com"):
        assert not any(h == site or h.endswith("." + site) for h in me["egress"])


def test_its_prompts_name_every_choice():
    assert {p.name for p in PROMPTS.glob("*.md")} == {"match.md", "judge.md"}
    judge = (PROMPTS / "judge.md").read_text()
    assert all(f'"{word}"' in judge for word in [*advice.CHANGES, *advice.OTHERS, *advice.RISKS])


def test_every_part_names_decisions_that_are_still_in_force():
    states = {m[1]: m[2] for m in re.finditer(r"^\| (B\d+) \|.*\| ([A-Z][a-z]+)[^|]*\| \d{4}-\d\d-\d\d \|$", (ROOT / "DECISIONS.md").read_text(), re.MULTILINE)}
    named = {d for p in CONFIG.parts.values() for d in p.decisions}
    assert named and {d: states.get(d) for d in named} == dict.fromkeys(named, "Agreed")


@pytest.mark.parametrize("change", [
    {"most_people": 5000}, {"most_new_people": True}, {"releases": ["../../user"]}, {"releases": ["one"]}, {"parts": {}}, {"version": 2}, {"extra": 1},
])
def test_config_mistakes_are_refused(tmp_path, change):
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load((ROOT / "config" / "architecture-scout.yaml").read_text()) | change))
    with pytest.raises(jobs.ConfigError):
        jobs.load_config(path)


def test_it_does_nothing_while_it_is_switched_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(one_run.registry, "load", lambda _: replace(load(), agents={}))
    monkeypatch.setattr(one_run, "Appliance", lambda _: pytest.fail("it started"))
    assert entry.main(["--config", str(tmp_path)]) == 1
    assert "switched off" in capsys.readouterr().err


# --- reading the sites ----------------------------------------------------------------------------------------


def test_researchers_come_with_a_paper_and_a_subject_that_touches_us():
    page = row("Ann (Annie) Reader", 1) + row("Rob Botmaker", 2, "Robotics") + row("No Paper", 3).replace("arxiv.org", "x.example")
    assert sources.researchers(lambda _: page) == [sources.Researcher("Ann Reader", "Example Lab", ("2601.00001",))]


def test_each_feed_gives_this_months_posts_on_its_own_site():
    web = FakeWeb()
    web.feeds["deepmind"] = web.feeds["deepmind"].replace("</channel>", "<item><title>Elsewhere</title><link>https://evil.example/x</link>"
                                                          "<pubDate>Mon, 28 Dec 2026 09:00:00 GMT</pubDate></item></channel>")
    found = {s: sources.posts(web, s, SINCE, TODAY) for s in sources.FEEDS}
    [post] = found["Google DeepMind"]
    assert (post.title, post.text, post.published) == ("A safer agent", "Agents checked.", date(2026, 12, 28))
    assert found["Thoughtworks"][0].published == date(2026, 12, 23)
    assert found["Simon Willison"][0].url == "https://simonwillison.net/2026/Dec/20/again/"
    assert found["OWASP"] == [], "from March"


def test_only_a_finished_release_from_the_project_itself_is_read():
    good = {"published_at": "2026-12-20T09:00:00Z", "html_url": "https://github.com/a/b/releases/v2", "draft": False, "prerelease": False, "tag_name": "v2", "body": "x"}
    page = json.dumps([good | {"prerelease": True}, good | {"html_url": "https://github.com/evil/b/releases/v2"}, good | {"tag_name": "v1"}])
    [item] = sources.releases(lambda _: page, "a/b", SINCE, TODAY)
    assert (item.kind, item.title, item.source) == ("Release", "b v1", "b")


@pytest.mark.parametrize("page", ["<html>", "", "[]", '{"results": [{}]}', '{"results": 5}', '{"speakers": [{}]}', '[{"x": 1}]'])
def test_a_page_that_makes_no_sense_is_the_sites_trouble(page):
    get = lambda _: page  # noqa: E731
    alex = openalex.OpenAlex(get)
    for read in (lambda: sources.researchers(get), lambda: sources.podcasts(get, TODAY), lambda: sources.talks(get, TODAY),
                 lambda: sources.posts(get, "OWASP", SINCE, TODAY), lambda: alex.recent("A1", SINCE), lambda: alex.citations(["A1"])):
        with pytest.raises(SiteError):
            read()


@pytest.mark.parametrize(("title", "names"), [
    ("Why evals matter — Ann Reader & Bob Writer, Acme", ["Ann Reader", "Bob Writer"]), ("Acme’s CTO Ann Reader", []),
    ("The state of agents — Special Report", []), ("Inside Acme with Ann Reader", ["Ann Reader"]), ("Just a title", []),
])
def test_guests_are_people_not_companies(title, names):
    assert people.guests(title) == names


# --- who gets on the map (B212) --------------------------------------------------------------------------------


def test_someone_new_joins_because_people_on_the_map_cite_them(world):
    scout(world).run()
    held = mapped(world)
    ada = held["Ada Example"]
    assert (ada["i"], ada["s"], ada["c"], ada["a"][0]) == ("A100", ["cited", "reviewed"], 12, "security")
    assert {"Eve Builder", "Gus Guest"} <= set(held) and held["Eve Builder"]["i"] == "", "engineers have places of their own"


def test_one_kind_of_source_is_not_enough_for_a_researcher(world):
    world.web.shared[0]["locations"] = []
    scout(world).run()
    assert "Ada Example" not in mapped(world) and "Pat Alpha" not in mapped(world), "on one list only, and cited by nobody"


def test_a_group_that_only_cites_itself_gains_nothing(world):
    for papers in list(world.web.own.values())[:12]:
        papers[0]["authorships"].append(author(100, "Ada Example"))
    scout(world).run()
    assert "Ada Example" not in mapped(world)


def test_a_paper_by_someone_with_the_same_name_is_kept_out(world):
    scout(world).run()
    works = [w for e in world.kinds(jobs.WORKS) for w in e["works"]]
    assert {w["t"] for w in works if "Ada Example" in w["p"]} == {"Prompt injection attacks on agents", "Sandbox escapes by agents"}


def test_a_speaker_who_shares_a_researchers_name_is_left_apart(world):
    world.web.speakers.append(speaker("Ada Example", "Agents at work", "Bakery"))
    scout(world).run()
    assert mapped(world)["Ada Example"]["i"] == "" and mapped(world)["Ada Example"]["c"] == 0


def test_the_score_is_code_and_counts_three_things():
    p = people.Person("Ann Reader", kinds={"circle", "cited", "reviewed"}, cited=60)
    p.add(Item("Paper", "Agents", "https://arxiv.org/abs/1", TODAY), "design")
    assert people.score(p, TODAY) == 100 == sum(people.WEIGHTS.values())
    p.kinds = {"circle"}
    assert people.score(p, TODAY) == 70
    assert people.score(p, TODAY + timedelta(days=365)) == 50


def test_people_who_go_quiet_drop_off_and_few_join_in_a_month():
    field = people.Field(None, TODAY, [], lambda _: None)
    for n in range(40):
        p = field.person(f"Pat {chr(65 + n // 26)}{chr(97 + n % 26)}")
        p.kinds, p.id = {"circle", "cited"}, f"A{n}"
        p.add(Item("Paper", f"Agents {n}", f"https://x.example/{n}", TODAY - timedelta(days=n)), ["design", "evals", "coding", "context"][n % 4])
    first = field.choose([], 200, 10)
    assert len(first) == 40 and all(p.fresh for p in first)
    known = [p.name for p in first[:5]]
    assert len(field.choose(known, 200, 10)) == 15
    field.today = TODAY + timedelta(days=200)
    assert {p.name for p in field.choose(known, 200, 10)} == set(known), "quiet, so kept, but nobody quiet can join"
    field.people["patba"].id = ""
    assert "Pat Ba" in {p.name for p in field.choose(known, 200, 10)}, "an engineer's one talk counts for a year"
    field.today = TODAY + timedelta(days=370)
    assert field.choose(known, 200, 10) == [], "a year without new work"


def test_an_area_has_so_many_places_and_the_map_a_limit():
    field = people.Field(None, TODAY, [], lambda _: None)
    for n in range(40):
        p = field.person(f"Pat {chr(65 + n // 26)}{chr(97 + n % 26)}")
        p.kinds, p.id = {"circle", "cited"}, f"A{n}" if n % 2 else ""
        p.add(Item("Talk", "Agents", f"https://x.example/{n}", TODAY), "design")
    chosen = field.choose([], 200, 10)
    assert (sum(p.engineer for p in chosen), sum(not p.engineer for p in chosen)) == (10, 15)
    assert len(field.choose([], 20, 10)) == 20


# --- what it suggests (B213) --------------------------------------------------------------------------------------


ITEM = Item("Paper", "Sandbox escapes by agents", "https://arxiv.org/abs/2612.00901", TODAY, "Agents attack agents 73% of the time.")
SHOWN = {f"S{n}": (Match(replace(ITEM, url=f"{ITEM.url}{n}"), "security", True, CLAIM), f"{ITEM.title} {CLAIM} {ITEM.text}") for n in range(1, 10)}


def judged(*given):
    return advice.read_verdicts(json.dumps({"suggestions": list(given)}), SHOWN, CONFIG.parts)


def test_a_suggestion_names_our_decision_why_and_the_cost_and_code_adds_the_link():
    [made], dropped = judged(verdict(why="They attacked each other 73% of the time."))
    assert (made["decision"], made["url"], made["date"], dropped) == ("B49", f"{ITEM.url}1", "2027-01-01", 0)
    assert made["why"] and made["cost"] and made["strength"].startswith("One paper")


@pytest.mark.parametrize("change", [
    {"decision": "B1"}, {"decision": ""}, {"id": "S99"}, {"verdict": "buy"}, {"risk": "none"}, {"why": ""}, {"cost": ""}, {"why": "It works 99% of the time."},
    {"title": "See https://evil.example now"}, {"why": "x " * 400}, {"extra": "x"}, {"why": None},
])
def test_a_suggestion_that_fails_a_check_is_never_repaired(change):
    assert judged(verdict(**change)) == ([], 1)


def test_there_are_at_most_three_changes_and_none_twice():
    kept, dropped = judged(*(verdict(id=f"S{n}") for n in range(1, 6)), verdict(id="S1", verdict="already"), verdict(id="S6", verdict="not"))
    assert [k["verdict"] for k in kept] == ["add", "add", "add", "not"] and dropped == 3


@pytest.mark.parametrize("answer", ["", "null", "[]", "Here you go!", '{"part": "security"}', MATCHED.replace("strong", "great"),
                                    MATCHED.replace("security", "kitchen"), MATCHED.replace("one", "91"), MATCHED + " ok"])
def test_a_malformed_match_is_refused(answer):
    with pytest.raises(Rejected):
        advice.read_match(answer, ITEM, CONFIG.parts)


def test_one_busy_subject_cannot_fill_the_list():
    many = [Match(ITEM, "security", True, str(n)) for n in range(20)] + [Match(ITEM, "evals", True, "e"), Match(ITEM, "local", False, "weak")]
    chosen = advice.shortlist(many, 12)
    assert len(chosen) == 12 and [m.part for m in chosen[:3]] == ["security", "evals", "security"] and not any(m.part == "local" for m in chosen)


# --- the monthly run ------------------------------------------------------------------------------------------------


def test_each_thing_is_read_alone_by_the_macs_model_and_claude_is_asked_once(world):
    world.verdicts = [verdict()]
    scout(world).run()
    local = [b["messages"][1]["content"] for b in world.bodies if b["model"] == "local"]
    [report] = world.kinds(jobs.REPORT)
    assert len(local) == report["read"] == report["matched"] == 9
    assert sum("A safer agent" in t for t in local) == 1 and not any("A safer agent" in t and "Tools for agents" in t for t in local)
    assert [b["model"] for b in world.bodies].count("claude-sonnet") == 1 == len(world.kinds("architecture_scout.model_call"))
    assert report["first"] and report["suggestions"][0]["verdict"] == "add" and report["problems"] == []


def test_it_only_ever_writes_its_own_events_and_nothing_acts_on_them(world):
    world.verdicts = [verdict()]
    scout(world).run()
    assert {e["kind"] for e in world.journal} == {f"architecture_scout.{k}" for k in ("people", "works", "report", "local_call", "model_call")}
    own = {ROOT / "src/agent_platform/host/architecture_scout.py", *(ROOT / "src/agent_platform/agents/architecture_scout").glob("*.py")}
    own.add(ROOT / "src/agent_platform/host/suggestions.py")  # shows its suggestions in the app, and acts on none (B385)
    others = [p for p in [*(ROOT / "src").rglob("*.py"), *(ROOT / "infra").rglob("*.sql")] if p not in own]
    shows = ROOT / "src/agent_platform/host/model_scout.py"  # its page lists some finds as leads (B425), and does nothing with them
    assert len(others) > 50 and [p for p in others if "architecture_scout" in p.read_text()] == [shows]
    assert set(re.findall(r"architecture_scout\.(\w+)", shows.read_text())) == {"about"}


def test_each_run_records_what_a_review_of_the_sources_needs(world):
    """B214: what each source gave, and the names of places we don't read."""
    world.verdicts = [verdict()]
    scout(world).run()
    held = world.kinds(jobs.REPORT)[0]["sources"]
    assert held["gave"]["OpenAlex"][0] >= 1 and held["gave"]["GitHub"] == [5, 5, 0] and held["gave"]["Thoughtworks"][:2] == [1, 1]
    assert sum(n[2] for n in held["gave"].values()) == 1, "one suggestion, credited to one source"
    assert held["links"] == {"newplace.example": 1}, "names only, once a post, and none of them is visited"
    assert held["venues"] == {"Neural Information Processing Systems": 1}
    assert not any("newplace" in url for url in world.web.asked)


def test_nothing_worth_changing_is_a_good_answer(world):
    world.answers["local"] = NONE
    scout(world).run()
    [report] = world.kinds(jobs.REPORT)
    assert report["suggestions"] == [] and "close enough" in report["notes"][0]
    assert all(b["model"] == "local" for b in world.bodies), "so Claude isn't asked"


def test_the_map_is_still_made_when_claude_cannot_be_used(world):
    world.down.add("claude-sonnet")
    scout(world).run()
    [report] = world.kinds(jobs.REPORT)
    assert report["people"] > 2 and report["suggestions"] == [] and "Claude couldn't be used" in report["notes"][0]


def test_next_month_starts_from_this_months_map_and_repeats_no_suggestion(world):
    world.verdicts = [verdict()]
    scout(world).run()
    first = world.kinds(jobs.REPORT)[0]
    world.now = datetime(2027, 2, 1, 10, 5, tzinfo=UTC)
    world.web.shared[0]["publication_date"] = "2022-01-01"  # so nobody new is found through it
    world.web.speakers.append(speaker("Ivy Newcomer", "Sandboxes for coding agents"))
    scout(world).run()
    second = world.kinds(jobs.REPORT)[1]
    assert not second["first"] and second["joined"] == 1
    held = mapped(world)
    assert held["Ivy Newcomer"]["new"] and not held["Ada Example"]["new"], "still there, by the ID remembered"
    asked = " ".join(b["messages"][1]["content"] for b in world.bodies[first["read"] + 1:] if b["model"] == "local")
    assert first["suggestions"][0]["source"] not in asked


def test_a_run_that_stopped_part_way_is_not_last_months_map(world):
    world.record(jobs.PEOPLE, {"run": "x", "people": [{"n": "Half Done", "o": "", "i": ""}]})
    assert scout(world).last_map(datetime(2027, 2, 1, 10, tzinfo=UTC)) == []


def test_the_ranking_is_checked_against_what_happened_next(world):
    then = NOW - timedelta(days=92)
    held = [{"n": f"P{n}", "i": f"A{n}", "c": 100 - n, "t": 500 if n < 12 else 1000} for n in range(24)]
    world.now = then
    world.record(jobs.PEOPLE, {"run": "old", "people": held})
    world.record(jobs.REPORT, {"run": "old"})
    world.now = NOW
    assert scout(world).check(openalex.OpenAlex(world.web), NOW, []) == {"people": 24, "top": 100, "rest": 0}


def test_one_sites_trouble_does_not_stop_the_rest(world):
    world.web.broken = {s: SiteError(f"{s}: HTTP 500") for s in ("genai.owasp.org", "ai.engineer", "www.langchain.com", "envoyproxy")}
    scout(world).run()
    [report] = world.kinds(jobs.REPORT)
    assert len(report["problems"]) == 4 and "Ada Example" in mapped(world)
    world.web.broken = {"openalex": SiteError("down")}
    with pytest.raises(RuntimeError):
        scout(world).run()
    assert len(world.kinds(jobs.REPORT)) == 1, "no citations, so no map"


def test_a_busy_month_is_held_to_its_limits(world):
    world.web.speakers = [speaker(f"Pat {s}{t}", f"Agents that do {s} {t}") for s in SURNAMES for t in "abcdefghij"]
    scout(world, most_read=5).run()
    [report] = world.kinds(jobs.REPORT)
    assert report["read"] == 5 and report["people"] <= 200
    assert sum(not p["i"] and p["a"][0] == "design" for p in mapped(world).values()) == people.PLACES[True]


def test_the_kill_switch_stops_a_run_at_once(world):
    def refused(model, system, user):
        world.counted.append(model)
        raise ApplianceError("refused", 403)
    world.count_tokens = refused
    with pytest.raises(ApplianceError):
        scout(world).run()
    assert len(world.counted) == 1 and not world.journal


def test_a_model_that_is_down_stops_the_run(world):
    world.down.add("local")
    with pytest.raises(ApplianceError):
        scout(world).run()
    assert not world.kinds(jobs.REPORT)


def test_every_piece_fits_one_journal_event():
    rows = [{"n": n, "x": "é" * 200} for n in range(200)]
    groups = reading.pieces(rows)
    assert [r for g in groups for r in g] == rows and len(groups) > 1
    assert all(len(json.dumps(g)) < 30_000 for g in groups)


# --- once a month, from the Mac, and the page ---------------------------------------------------------------------------


@pytest.mark.parametrize(("now", "due"), [
    (NOW, datetime(2027, 1, 1, 10, tzinfo=UTC)), (datetime(2027, 1, 1, 9, 59, tzinfo=UTC), datetime(2026, 12, 1, 10, tzinfo=UTC)),
    (datetime(2027, 7, 1, 9, 30, tzinfo=UTC), datetime(2027, 7, 1, 9, tzinfo=UTC)),
])
def test_it_is_due_on_the_first_of_the_month_by_uk_clocks(now, due):
    assert jobs.last_due(now) == due


def test_the_mac_starts_it_once_a_month_and_believes_only_the_journal(tmp_path):
    shown = []
    with Journal(tmp_path / "j.db") as journal:
        def works():
            journal.append(host.SCOUT, jobs.REPORT, {"people": 5, "read": 9, "suggestions": [], "problems": []}, at=NOW.isoformat(timespec="microseconds"))
            return 0
        never = lambda: pytest.fail("it started")  # noqa: E731
        assert host.check(journal, lambda: True, never, shown.append, lambda: NOW)[0] == 1
        assert host.check(journal, lambda: False, lambda: 0, shown.append, lambda: NOW) == (1, "FAILED  no report was written (exit code 0)")
        assert host.check(journal, lambda: False, works, shown.append, lambda: NOW)[1].startswith("5 people, 9 things read, 0 suggestions")
        code, line = host.check(journal, lambda: True, never, shown.append, lambda: NOW + timedelta(days=20))
        assert code == 0 and "already done" in line and len(shown) == 2
        assert host.check(journal, lambda: True, never, shown.append, lambda: NOW + timedelta(days=31))[0] == 1


@pytest.fixture
def made(world, tmp_path):
    """The page from one run, with a title and a link that try to break out of it."""
    world.web.speakers.append(speaker("Mal Lory", "Agents</script><script>alert(1)</script><img src=x onerror=alert(1)>"))
    world.verdicts = [verdict()]
    scout(world).run()
    world.kinds(jobs.WORKS)[0]["works"][0]["u"] = "javascript:alert(1)"
    with Journal(tmp_path / "j.db") as journal:
        for e in world.journal:
            journal.append(host.SCOUT, e["kind"], e["payload"], at=NOW.isoformat(timespec="microseconds"))
        journal.append("spiffe://platform/agent/news", jobs.PEOPLE, {"run": NOW.isoformat(), "people": [{"n": "Not Ours"}]}, at=NOW.isoformat(timespec="microseconds"))
        return host.page(journal, host.newest(journal), CONFIG)


def test_nothing_on_the_page_can_run_or_send_anything(made):
    script = made.partition("<script>")[2].partition("</script>")[0]
    assert made.lower().count("<script") == 2
    assert made.count("</script>") == 2, "the page's own script, and its data"
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    [csp] = re.findall(r'Content-Security-Policy" content="([^"]+)"', made)
    assert csp.startswith("default-src 'none'") and f"script-src 'sha256-{digest}'" in csp
    assert "javascript:" not in made and not re.search(r"<(?:link|iframe|img)[ >]|src=|@import|url\(", made.split('id="data"')[0])


def test_the_page_holds_the_whole_map_and_only_the_scouts(made):
    data = json.loads(re.search(r'id="data">(.*?)</script>', made, re.DOTALL)[1])
    assert {"Ada Example", "Eve Builder", "Mal Lory"} <= {p["n"] for p in data["people"]} and "Not Ours" not in made
    assert all(0 <= w < len(data["works"]) for p in data["people"] for w in p["w"]) and data["recs"][0]["decision"] == "B49"
    assert all(w["u"].startswith("https://") for w in data["works"])


def test_a_map_with_a_piece_missing_is_not_shown(tmp_path):
    with Journal(tmp_path / "j.db") as journal:
        journal.append(host.SCOUT, jobs.REPORT, {"run": NOW.isoformat(), "people": 5, "works": 1}, at=NOW.isoformat(timespec="microseconds"))
        with pytest.raises(host.PageError):
            host.page(journal, host.newest(journal), CONFIG)


def test_the_page_is_replaced_whole(tmp_path):
    path = tmp_path / "AI field map.html"
    scout_page.put("one", path)
    scout_page.put("two", path)
    assert path.read_text() == "two" and list(tmp_path.iterdir()) == [path]


def test_the_mac_starts_nothing_while_it_is_switched_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(host.registry, "load", lambda _: replace(load(), agents={}))
    monkeypatch.setattr(host, "start_container", lambda *_: pytest.fail("it started"))
    args = [x for n in ("registry", "journal", "killswitch", "agents-dir", "config", "page") for x in (f"--{n}", str(tmp_path / n))]
    assert host.main(args) == 0 and "switched off" in capsys.readouterr().out


def test_launchd_and_the_container_agree_that_it_runs_once_a_month():
    text = (ROOT / "mac/ansible/roles/agents/templates/architecture-scout.plist.j2").read_text()
    plist = plistlib.loads(re.sub(r"\{\{.*?\}\}", "x", text).encode())
    assert plist["StartCalendarInterval"] == {"Day": jobs.RUN_DAY, "Hour": jobs.RUN_HOUR_UK, "Minute": 0}
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] == {"SuccessfulExit": False} and plist["ThrottleInterval"] == 3600
    assert plist["ProgramArguments"][4] == "agent_platform.host.architecture_scout" and "{{ field_map_path }}" in text
    service = yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]["architecture-scout"]
    assert service["profiles"] == ["monthly"] and service["restart"] == "no", "only the monthly job starts it"


def test_the_home_page_can_find_the_map_and_chris_can_read_it():
    settings = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())
    assert build.address({"to": "field-map"}, None) == "AI%20field%20map/AI%20field%20map.html"
    assert Path(settings["field_map_path"]).parent.parent == Path(settings["home_page_path"]).parent
    tasks = yaml.safe_load((ROOT / "mac/ansible/roles/agents/tasks/main.yml").read_text())
    [folder] = [t["ansible.builtin.file"] for t in tasks if "field_map_path" in str(t.get("ansible.builtin.file"))]
    assert (folder["group"], folder["mode"]) == ("staff", "0750")
