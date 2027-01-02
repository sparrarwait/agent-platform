"""Crazy Dave: where it looks, what counts as an idea, and its weekly run (decisions B200 to B203)."""

from __future__ import annotations

import json
import plistlib
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import pytest
import yaml
from test_ops_agent import FakeAppliance

from agent_platform import context, platformd
from agent_platform.agents import one_run, reading
from agent_platform.agents.appliance import WAITS, ApplianceError, record_patiently
from agent_platform.agents.crazy_dave import __main__ as entry
from agent_platform.agents.crazy_dave import ideas, jobs, site_check, sources
from agent_platform.agents.crazy_dave.ideas import Rejected
from agent_platform.agents.crazy_dave.sources import Post
from agent_platform.agents.crazy_dave.jobs import load_config
from agent_platform.agents.web import SiteError
from agent_platform.host import crazy_dave as host
from agent_platform.identity.registry import load
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
DAVE = load().agents["crazy-dave"]
CONFIG = jobs.load_config(ROOT / "config" / "crazy-dave.yaml")
NOW = datetime(2026, 12, 26, 8, 5, tzinfo=UTC)  # a Saturday
SINCE = NOW - jobs.WEEK
RULE = "Buy the 10 shares that fell most in December and sell them at the end of January."
GOOD = {"idea": True, "rule": RULE, "why": "Selling for tax reasons ends with the year.", "one_company": False,
        "trades": "shares", "data": "daily_prices", "buy_words": "I buy the 10 worst shares of December",
        "sell_words": "sell at the end of January"}
NONE = json.dumps({"idea": False})
POST = Post("Elite Trader", "December losers", "https://www.elitetrader.com/et/threads/december-losers.1/", NOW,
            "I buy the 10 worst shares of December and sell at the end of January. Tax selling ends.")


# --- the web, as far as this agent can see it --------------------------------------------------------------


def stamp(days_ago):
    return format_datetime(NOW - timedelta(days=days_ago), usegmt=True)


def feed(*items):
    return ('<?xml version="1.0"?><rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>'
            f'{"".join(items)}</channel></rss>')


def thread(slug, days_ago=1.0, body="Some words.", host_="www.elitetrader.com"):
    return (f"<item><title>About {slug}</title><pubDate>{stamp(days_ago)}</pubDate><link>https://{host_}/et/threads/{slug}/</link>"
            f'<content:encoded><![CDATA[<div class="bbWrapper">{body}</div>]]></content:encoded></item>')


def roundup(*entries, days_ago=1.0):
    """As Quantocracy sends it, unpaired </p> included."""
    rows = "".join(f'<li><div class="qo-entry"><div class="qo-content-col"><a class="qo-title" href="{url}" target="_blank">'
                   f'{title}</a></p><div class="qo-description">{text}</div></div></div></li>' for title, url, text in entries)
    return (f"<item><title>Recent Quant Links</title><link>https://quantocracy.com/x/</link><pubDate>{stamp(days_ago)}</pubDate>"
            f'<content:encoded><![CDATA[<p>Our <a href="https://quantocracy.com/">Quant Mashup</a>.</p><div id="qo-mashup"><ul>{rows}</ul>'
            f'</div><p>The post <a href="https://quantocracy.com/x/">Recent</a> appeared first.</p>]]></content:encoded></item>')


def hit(number, title, days_ago=1.0, **more):
    return {"objectID": number, "title": title, "created_at_i": int((NOW - timedelta(days=days_ago)).timestamp()), **more}


def paper(number, days_ago=1.0):
    return (f"<entry><id>http://arxiv.org/abs/{number}v1</id><title>Paper\n {number}</title><summary>We study\n shares.</summary>"
            f"<published>{(NOW - timedelta(days=days_ago)).isoformat()}</published></entry>")


class FakeWeb:
    def __init__(self):
        self.asked = []
        self.pages = {"elitetrader": feed(thread("one.1")),
                      "feedburner": feed(roundup(("Two [A Blog]", "https://blog.example/two", "Blog words. Sell options on calm days. Buy them back and close at the holiday."))),
                      "algolia": json.dumps({"hits": [hit("3", "Three")]}),
                      "arxiv": f'<feed xmlns="http://www.w3.org/2005/Atom">{paper("2612.00004")}</feed>'}

    def __call__(self, url):
        self.asked.append(url)
        page = next(p for k, p in self.pages.items() if k in url)
        if isinstance(page, Exception):
            raise page
        return page


@pytest.fixture
def world():
    appliance = FakeAppliance()
    appliance.now, appliance.web, appliance.said = NOW, FakeWeb(), {}
    chat = appliance.chat

    def answer(body):
        """`said` maps words in a post to the model's answer to it. Anything else holds no idea."""
        shown = body["messages"][1]["content"]
        appliance.answers["local"] = next((a for k, a in appliance.said.items() if k in shown), NONE)
        return chat(body)
    appliance.chat = answer
    return appliance


def dave(world, **config):
    return jobs.Dave(world, world.web, replace(CONFIG, **config), context.load(), ROOT / "prompts",
                     clock=lambda: world.now, log=lambda _: None, sleep=lambda _: None)


# --- what the agent may do -----------------------------------------------------------------------------------


def test_it_can_read_four_sites_and_write_its_own_journal_and_nothing_more():
    addresses = (sources.FORUM, sources.BLOGS, sources.HACKER_NEWS, sources.ARXIV)
    assert {a.split("/")[2] for a in addresses} == set(DAVE.egress)
    assert (DAVE.services, DAVE.broker, DAVE.claude_budget_usd_month, DAVE.permission_level) == (("journal-own",), False, 0, 0)
    assert context.load().agents["crazy-dave"].input_tokens["claude"] == 0


def test_the_sites_that_refuse_robots_are_not_on_the_list():
    for site in ("reddit.com", "alphaarchitect.com", "quantpedia.com", "finance.yahoo.com"):
        assert not any(h == site or h.endswith("." + site) for h in DAVE.egress)


def test_its_one_prompt_exists_and_names_every_choice():
    [prompt] = (ROOT / "prompts" / "crazy-dave").glob("*.md")
    assert prompt.name == "find.md"
    assert all(word in prompt.read_text() for word in [*ideas.TRADES, *ideas.DATA, *ideas.FIELDS])


@pytest.mark.parametrize("change", [
    {"most_per_site": 500}, {"most_per_site": True}, {"forums": []}, {"forums": ["../../evil"]}, {"searches": ["a&tags=x"]},
    {"subjects": ["cs.AI"]}, {"not_companies": [True]}, {"version": 2}, {"extra": 1},
])
def test_config_mistakes_are_refused(tmp_path, change):
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load((ROOT / "config" / "crazy-dave.yaml").read_text()) | change))
    with pytest.raises(jobs.ConfigError):
        jobs.load_config(path)


def test_it_does_nothing_while_it_is_switched_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(one_run.registry, "load", lambda _: replace(load(), agents={"crazy-dave": replace(DAVE, live=False)}))
    monkeypatch.setattr(one_run, "Appliance", lambda _: pytest.fail("it started"))
    assert entry.main(["--config", str(tmp_path)]) == 1
    assert "switched off" in capsys.readouterr().err


# --- reading the sites ----------------------------------------------------------------------------------------


def test_the_forum_gives_this_weeks_threads_and_no_other_address():
    page = feed(thread("new.1", body="Words <script>x</script>"), thread("old.2", 8), thread("later.3", -1),
                thread("elsewhere.4", host_="evil.example"), thread("no-number"))
    [post] = sources.forum(lambda _: page, "stocks.51", SINCE, NOW)
    assert (post.title, post.url, post.text) == ("About new.1", "https://www.elitetrader.com/et/threads/new.1/", "Words")


def test_the_round_up_becomes_one_post_for_each_blog():
    page = feed(roundup(("One [A]", "https://a.example/1?x=1&amp;y=2", "First &amp; <b>words</b>."), ("Two [B]", "http://b.example/", "Plain."),
                        ("Three [C]", "https://c.example/3", "Last words.")), roundup(("Old", "https://d.example/", "x"), days_ago=9))
    posts = sources.blogs(lambda _: page, SINCE, NOW)
    assert [(p.title, p.url, " ".join(p.text.split())) for p in posts] == [
        ("One [A]", "https://a.example/1?x=1&y=2", "First & words."), ("Three [C]", "https://c.example/3", "Last words.")]


def test_hacker_news_links_to_the_discussion_not_to_where_the_post_points():
    page = json.dumps({"hits": [hit("7", "Mine", url="https://evil.example/", story_text="<p>I &amp; my rule</p>"), hit("8", "Old", 9),
                                hit("../9", "Odd")]})
    [post] = sources.hacker_news(lambda _: page, "trading strategy", SINCE, NOW)
    assert (post.url, post.text) == ("https://news.ycombinator.com/item?id=7", "I & my rule")


def test_arxiv_is_asked_for_this_week_only():
    asked = []
    page = f'<feed xmlns="http://www.w3.org/2005/Atom">{paper("2612.00001")}{paper("2612.00002", 8)}</feed>'
    [post] = sources.papers(lambda url: asked.append(url) or page, ["q-fin.TR", "q-fin.PM"], SINCE, NOW)
    assert (post.title, post.url, post.text) == ("Paper 2612.00001", "https://arxiv.org/abs/2612.00001", "We study shares.")
    assert "%28cat:q-fin.TR+OR+cat:q-fin.PM%29+AND+submittedDate:%5B202612190805+TO+202612260805%5D" in asked[0]


@pytest.mark.parametrize("page", ["<html>", "", feed(), '<!DOCTYPE x [<!ENTITY a "b">]><rss/>', "[]", '{"hits": [{}]}', '{"hits": 5}'])
def test_a_page_that_makes_no_sense_is_the_sites_trouble(page):
    for read in (lambda: sources.forum(lambda _: page, "stocks.51", SINCE, NOW), lambda: sources.blogs(lambda _: page, SINCE, NOW),
                 lambda: sources.hacker_news(lambda _: page, "backtest", SINCE, NOW)):
        with pytest.raises(SiteError):
            read()


def test_a_long_post_is_cut_and_says_so():
    [post] = sources.forum(lambda _: feed(thread("long.1", body="word " * 5000)), "stocks.51", SINCE, NOW)
    assert len(post.text) < reading.MOST_TEXT + 50 and "more characters left out]" in post.text


# --- what counts as an idea (B202) --------------------------------------------------------------------------------


def read(**change):
    return ideas.read(json.dumps(GOOD | change), POST, CONFIG.not_companies)


def test_an_idea_keeps_its_link_and_date_from_code():
    idea = read()
    assert (idea.rule, idea.url, idea.published, idea.testable) == (RULE, POST.url, "2026-12-26", True)
    assert ideas.read(f"```json\n{NONE}\n```", POST, CONFIG.not_companies) is None


@pytest.mark.parametrize("change", [
    {"one_company": True}, {"rule": "Buy $NVDA when it falls and sell when it recovers."},
    {"rule": "Buy NVDA when it falls and sell when it recovers."}, {"rule": "Buy shares in (ACME) before results and hold."},
])
def test_an_idea_about_one_company_is_thrown_out(change):
    with pytest.raises(Rejected, match="one company"):
        read(**change)


def test_market_words_in_capitals_are_not_companies():
    assert read(rule="Buy SPY when its RSI is low and the VIX is falling.").rule
    assert read(why="Everyone will soon own $ACME.").why == "", "a reason that names one is dropped"


@pytest.mark.parametrize("change", [
    {"rule": "Buy the 25 shares that fell most."}, {"rule": "See https://evil.example for the rule."}, {"rule": ""}, {"rule": "x" * 500},
    {"rule": None}, {"trades": "gold"}, {"data": "secret"}, {"one_company": "no"}, {"idea": "yes"}, {"extra": 1},
])
def test_an_answer_that_fails_a_check_is_never_repaired(change):
    with pytest.raises(Rejected):
        read(**change)


@pytest.mark.parametrize("answer", ["", "null", "[]", "Here you go!", '{"idea": true}', NONE + " ok"])
def test_a_malformed_answer_is_refused(answer):
    with pytest.raises(Rejected):
        ideas.read(answer, POST, CONFIG.not_companies)


def test_line_breaks_quote_marks_and_capitals_do_not_spoil_a_true_quote():
    assert read(buy_words="\u201cI BUY the 10\nworst shares\u2026\u201d").rule == RULE


@pytest.mark.parametrize("change", [
    {"sell_words": "sell when the price gaps up"},  # not in the post
    {"sell_words": ""}, {"buy_words": "I buy"},  # too short to prove anything
    {"buy_words": "worst shares of December"}, {"sell_words": "Tax selling"}, {"sell_words": "the 10 worst shares"},  # not about it
    {"buy_words": "I buy sell at the end of January"},  # two pieces joined
    {"buy_words": "buy the 10 worst share"},  # half a word
])
def test_an_idea_needs_the_posts_own_words_for_getting_in_and_out(change):
    """B204: on the first real list the model had made up the missing half of several rules."""
    with pytest.raises(Rejected, match=ideas.NOT_QUOTED):
        read(**change)


def test_a_rule_told_as_what_to_hold_is_not_lost():
    """Wrongly dropped until 2 January 2027: "hold X while ..., else flat" has no word such as buy."""
    rule = "Hold the index while its close is above its 200-day average, else hold cash."
    post = replace(POST, text="The rule: hold the index while the daily close is above its 200-day average, else flat.")
    words = "hold the index while the daily close is above its 200-day average"
    assert ideas.read(json.dumps(GOOD | {"rule": rule, "why": "", "trades": "funds", "buy_words": words, "sell_words": words}),
                      post, CONFIG.not_companies)


def test_the_list_says_what_each_site_gave_and_why_ideas_were_dropped(world):
    with_ideas(world)
    world.said["Tax selling"] = json.dumps(GOOD | {"sell_words": "sell when it feels right"})
    dave(world).run()
    [event] = world.kinds(jobs.LIST)
    assert event["sites"] == {"Elite Trader": 2, "Quantocracy": 1, "Hacker News": 1, "arXiv": 1}
    assert "Read: 2 from Elite Trader, 1 from" in event["text"] and event["refused"][ideas.NOT_QUOTED] == 1
    assert "1 thrown out because the post doesn't say both when to buy and when to sell." in event["text"]
    assert "model's answer failed" not in event["text"]


def test_only_shares_on_daily_prices_can_be_tested_now():
    assert not read(trades="options").testable and not read(data="intraday_prices").testable
    assert not read(trades="short_selling").testable, "the tests only buy"


# --- the weekly run --------------------------------------------------------------------------------------------------


def with_ideas(world):
    world.web.pages["elitetrader"] = feed(thread("one.1", body=POST.text), thread("pump.2", body="Buy ACME now, 10 times your money."))
    world.said = {"Tax selling": json.dumps(GOOD), "Buy ACME": json.dumps(GOOD | {"rule": "Buy ACME now and hold it for a month."}),
                  "Blog words": json.dumps(GOOD | {"rule": "Sell options on calm days before a holiday.", "why": "", "trades": "options",
                                                 "buy_words": "Sell options on calm days", "sell_words": "Buy them back and close at the holiday"})}


def test_the_list_says_what_was_found_and_that_nothing_is_tested(world):
    with_ideas(world)
    dave(world).run()
    [event] = world.kinds(jobs.LIST)
    text = event["text"]
    assert text.startswith("STRATEGY IDEAS, SATURDAY 26 DECEMBER 2026\n\nCrazy Dave read 5 posts and papers and kept 2 ideas. "
                           "None has been tested, and none is advice.\n\nWE HAVE THE PRICES TO TEST THESE\n\n- Buy the 10 shares")
    assert "Elite Trader, 25 December\n  https://www.elitetrader.com/et/threads/one.1/" in text
    assert "THESE NEED SOMETHING WE DON'T HAVE\n\n- Sell options on calm days before a holiday.\n  Trades options, using daily prices." in text
    assert "1 thrown out for being about one company." in text and "ACME" not in text
    assert event["refused"] == {"about one company": 1} and event["problems"] == []
    assert [i["testable"] for i in world.kinds(jobs.IDEA)] == [True, False]


def test_each_post_is_read_alone_by_the_macs_own_model(world):
    with_ideas(world)
    dave(world).run()
    assert {b["model"] for b in world.bodies} == {"local"} and len(world.bodies) == 5
    shown = [b["messages"][1]["content"] for b in world.bodies]
    assert sum("Tax selling" in s for s in shown) == 1 and not any("Tax selling" in s and "ACME" in s for s in shown)
    assert len(world.kinds("crazy_dave.local_call")) == 5


def test_an_idea_only_ever_reaches_its_own_list(world):
    """B203: nothing it finds asks for a test, and no other code reads its events."""
    with_ideas(world)
    dave(world).run()
    assert {e["kind"] for e in world.journal} == {"crazy_dave.local_call", jobs.IDEA, jobs.LIST}
    own = {ROOT / "src/agent_platform/host/crazy_dave.py", *(ROOT / "src/agent_platform/agents/crazy_dave").glob("*.py")}
    tester = ROOT / "src/agent_platform/evals/readers.py"  # runs its code on made-up posts (B217), and reads no events
    assert not re.search(r"dave\.(IDEA|LIST)|crazy_dave\.(idea|list)", tester.read_text())
    own.add(tester)
    own.add(ROOT / "src/agent_platform/host/suggestions.py")  # shows them in the app, and acts on none (B385)
    others = [p for p in [*(ROOT / "src").rglob("*.py"), *(ROOT / "infra").rglob("*.sql")] if p not in own]
    assert len(others) > 50 and not [p for p in others if "crazy_dave" in p.read_text()]


def test_an_idea_is_not_offered_twice(world):
    with_ideas(world)
    dave(world).run()
    world.now = NOW + timedelta(days=5)
    dave(world).run()
    assert "kept 0 ideas" not in world.kinds(jobs.LIST)[1]["text"], "the same week, so the same list"
    assert len(world.kinds(jobs.IDEA)) == 2, "recorded once"
    world.now = NOW + timedelta(days=7)
    world.web.pages["elitetrader"] = feed(thread("one.1", -6, POST.text))
    dave(world).run()
    assert "read 0 posts" in world.kinds(jobs.LIST)[2]["text"]


def test_the_same_rule_in_two_places_is_one_idea(world):
    world.web.pages["elitetrader"] = feed(thread("a.1", body=POST.text), thread("b.2", body=POST.text))
    world.said = {"Tax selling": json.dumps(GOOD)}
    dave(world).run()
    assert len(world.kinds(jobs.IDEA)) == 1


def test_a_busy_site_or_week_is_held_to_its_limit(world):
    world.web.pages["elitetrader"] = feed(*(thread(f"t{i}.{i}", body=f"{POST.text} Way{i:03}.") for i in range(60)))
    world.said = {f"Way{i:03}": json.dumps(GOOD | {"rule": f"{RULE} {'x' * (i + 1)}"}) for i in range(60)}
    dave(world).run()
    [event] = world.kinds(jobs.LIST)
    assert event["read"] == CONFIG.most_per_site + 3 and event["ideas"] == jobs.MOST_IDEAS == len(world.kinds(jobs.IDEA))
    assert "20 more ideas didn't fit" in event["text"] and "20 posts left out" in event["problems"][0]
    assert "Elite Trader: 20 posts left out, too many." in event["text"] and "couldn't be read" not in event["text"]


def test_one_sites_trouble_does_not_stop_the_rest(world):
    world.web.pages["arxiv"] = SiteError("export.arxiv.org: HTTP 500")
    dave(world).run()
    [event] = world.kinds(jobs.LIST)
    assert event["problems"] == ["export.arxiv.org: HTTP 500"] and "1 thing couldn't be read" in event["text"]
    world.web.pages = {"": SiteError("down")}
    with pytest.raises(RuntimeError):
        dave(world).run()


def test_the_kill_switch_stops_a_run_at_once(world):
    def refused(model, system, user):
        world.counted.append(model)
        raise ApplianceError("refused", 403)
    world.count_tokens = refused
    with pytest.raises(ApplianceError):
        dave(world).run()
    assert len(world.counted) == 1 and not world.journal


def test_a_model_that_is_down_stops_the_run_but_one_bad_post_does_not(world):
    world.down.add("local")
    with pytest.raises(ApplianceError):
        dave(world).run()
    assert not world.kinds(jobs.LIST)
    world.down.clear()
    chat = world.chat

    def fussy(body):
        if "About one" in body["messages"][1]["content"]:
            raise ApplianceError("HTTP 500", 500)
        return chat(body)
    world.chat = fussy
    dave(world).run()
    assert world.kinds(jobs.LIST)[0]["refused"] == {"the model gave no usable answer": 1}


# --- once a week, from the Mac (B200) ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("now", "due"), [
    (NOW, datetime(2026, 12, 26, 8, tzinfo=UTC)), (datetime(2026, 12, 26, 7, 59, tzinfo=UTC), datetime(2026, 12, 19, 8, tzinfo=UTC)),
    (datetime(2027, 1, 1, tzinfo=UTC), datetime(2026, 12, 26, 8, tzinfo=UTC)),
    (datetime(2027, 6, 5, 7, 30, tzinfo=UTC), datetime(2027, 6, 5, 7, tzinfo=UTC)),
])
def test_it_is_due_on_saturday_morning_by_uk_clocks(now, due):
    assert jobs.last_due(now) == due


def test_the_mac_starts_it_once_a_week_and_believes_only_the_journal(tmp_path):
    with Journal(tmp_path / "j.db") as journal:
        def works():
            journal.append(host.DAVE, jobs.LIST, {"read": 5, "ideas": 2}, at=NOW.isoformat(timespec="microseconds"))
            return 0
        never = lambda: pytest.fail("it started")  # noqa: E731
        assert host.check(journal, lambda: True, never, lambda: NOW)[0] == 1
        assert host.check(journal, lambda: False, lambda: 0, lambda: NOW) == (1, "FAILED  no list was written (exit code 0)")
        assert host.check(journal, lambda: False, works, lambda: NOW) == (0, "5 posts read, 2 ideas kept")
        assert host.check(journal, lambda: False, never, lambda: NOW + timedelta(days=6)) == (0, "already done this week")
        assert host.check(journal, lambda: True, never, lambda: NOW + timedelta(days=7))[0] == 1


def test_the_mac_starts_nothing_while_it_is_switched_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(host.one_run.registry, "load", lambda _: replace(load(), agents={"crazy-dave": replace(DAVE, live=False)}))
    monkeypatch.setattr(host, "start_container", lambda *_: pytest.fail("it started"))
    args = [x for n in ("registry", "journal", "killswitch", "agents-dir") for x in (f"--{n}", str(tmp_path / n))]
    assert host.main(args) == 0 and "switched off" in capsys.readouterr().out


def test_launchd_and_the_container_agree_that_it_runs_once_a_week():
    text = (ROOT / "mac/ansible/roles/agents/templates/crazy-dave.plist.j2").read_text()
    plist = plistlib.loads(re.sub(r"\{\{.*?\}\}", "x", text).encode())
    # launchd counts Sunday as 0, Python counts Monday as 0.
    assert plist["StartCalendarInterval"] == {"Weekday": jobs.RUN_DAY + 1, "Hour": jobs.RUN_HOUR_UK, "Minute": 0}
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] == {"SuccessfulExit": False} and plist["ThrottleInterval"] == 3600
    assert plist["ProgramArguments"][4] == "agent_platform.host.crazy_dave"
    service = yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]["crazy-dave"]
    assert service["profiles"] == ["weekly"] and service["restart"] == "no", "only the weekly job starts it"


# --- a busy journal -------------------------------------------------------------------------------------------


def test_a_long_run_stays_under_the_journals_limit(world):
    """Its first run would have written 60 events in a minute, and platformd refuses the next one."""
    clock, written = [0.0], []
    agent = dave(world)
    agent.sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    record = world.record
    world.record = lambda kind, payload: (written.append(clock[0]), record(kind, payload))[1]  # the model takes no time at all
    world.web.pages["elitetrader"] = feed(*(thread(f"t{i}.{i}", body=f"{POST.text} Way{i:03}.") for i in range(60)))
    world.web.pages["algolia"] = json.dumps({"hits": [hit(str(i), f"Post {i}") for i in range(40)]})
    world.said = {f"Way{i:03}": json.dumps(GOOD | {"rule": f"{RULE} {'x' * (i + 1)}"}) for i in range(60)}
    agent.run()
    most, window = platformd.LIMITS["events"]
    assert len(written) > most + 20
    assert max(sum(start <= at <= start + window for at in written) for start in written) < most


@pytest.mark.parametrize("status", [429, 503])
def test_a_busy_journal_is_tried_again_and_the_waits_outlast_its_minute(world, status):
    record, waits, failures = world.record, [], [status] * len(WAITS)

    def busy(kind, payload):
        if failures:
            raise ApplianceError("busy", failures.pop())
        return record(kind, payload)
    world.record = busy
    assert record_patiently(world, jobs.LIST, {}, waits.append) == 1
    assert len(world.journal) == 1 and sum(waits) > platformd.LIMITS["events"][1]
    failures[:] = [status] * 10
    with pytest.raises(ApplianceError):
        record_patiently(world, jobs.LIST, {}, waits.append)


def test_a_write_the_gateway_refuses_is_not_tried_again(world):
    def refused(kind, payload):
        raise ApplianceError("refused", 403)
    world.record = refused
    with pytest.raises(ApplianceError):
        record_patiently(world, jobs.LIST, {}, lambda _: pytest.fail("it waited"))


def test_one_lost_connection_does_not_end_the_run(world, monkeypatch):
    """What stopped the first run, on 23 December 2026: one write out of 53 never reached the Mac."""
    monkeypatch.setattr(record_patiently, "__defaults__", (lambda _: None,))
    record, failures = world.record, [503]

    def once(kind, payload):
        if failures:
            raise ApplianceError("no connection", failures.pop())
        return record(kind, payload)
    world.record = once
    dave(world).run()
    assert len(world.kinds(jobs.LIST)) == 1 and len(world.kinds("crazy_dave.local_call")) == 4


def test_the_site_check_asks_each_source_and_names_the_ones_that_fail():
    """B350: what the owner runs after an install, since the tests never reach the real sites."""
    asked, said = [], []

    def get(url: str) -> str:
        asked.append(url)
        raise SiteError("refused")

    config = load_config(Path(__file__).resolve().parents[1] / "config" / "crazy-dave.yaml")
    wanted = len(config.forums) + 1 + len(config.searches) + 1
    assert site_check.check(get, config, datetime.now(UTC), said.append) == wanted == len(asked) == len(said)
    assert all(line.startswith("PROBLEM  ") for line in said)
