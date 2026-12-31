"""The learning area (B180) must describe the platform as it is, and teach only rules that are true."""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agent_platform.host import loops
from agent_platform.agents.chaos.attempts import ATTEMPTS
from agent_platform.appliance import render
from agent_platform.identity import registry as registry_mod
from agent_platform.investment import backtest
from agent_platform.learning import build, gateway
from agent_platform.pages import explainers

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = registry_mod.load()
DATA = build.content()
PARTS = DATA["map"]["parts"]
IDS = {p["id"] for p in PARTS}


def covered(kind: str) -> list[str]:
    return [name for p in PARTS for name in p.get("covers", {}).get(kind, [])]


def test_every_container_and_role_is_on_the_map():
    """Something new isn't finished until the map says what it is for: add it to learn/map.yaml."""
    containers = [s for f in (ROOT / "mac").glob("*/compose.yaml") for s in yaml.safe_load(f.read_text())["services"]]
    roles = [r.name for r in (ROOT / "mac/ansible/roles").iterdir() if (r / "tasks/main.yml").exists()]
    assert sorted(covered("containers")) == sorted(containers)
    assert sorted(covered("roles")) == sorted(roles)


def test_every_link_and_step_points_at_a_real_part():
    links = {link["id"]: link for link in DATA["map"]["links"]}
    assert all({link["from"], link["to"]} <= IDS for link in links.values())
    for journey in DATA["map"]["journeys"]:
        for step in journey["steps"]:
            assert step["at"] in IDS
            assert set(step["links"]) <= set(links)


def test_every_part_has_a_full_page():
    """learn/components/<id>.yaml, in the same shape as the others."""
    assert set(DATA["pages"]) == IDS
    for name, page in DATA["pages"].items():
        assert page["id"] == name
        for section in ("title", "short", "inside", "fails", "fails_note", "decisions", "what_if", "deeper", "reading", "words"):
            assert page.get(section), f"{name} has no {section}"
        assert len(page["short"]) == 2 and len(page["what_if"]) >= 3
        check_questions_and_reading(page)


def check_questions_and_reading(page):
    questions = [w["q"] for w in page["what_if"]]
    assert len(set(questions)) == len(questions)  # marks are kept by question
    assert all(r["url"].startswith("https://") for r in page["reading"])


def test_every_topic_has_a_full_page():
    """learn/topics/<id>.yaml: an idea followed through several parts (B182)."""
    assert not IDS & set(DATA["topics"])
    for name, page in DATA["topics"].items():
        assert page["id"] == name
        assert all(len(o["cells"]) == len(page["explore"]["headings"]) for o in page.get("explore", {}).get("options", []))
        for section in ("name", "title", "what", "about", "short", "steps", "fails", "fails_note", "decisions", "what_if",
                        "deeper", "reading", "words"):
            assert page.get(section), f"{name} has no {section}"
        assert set(page["about"]) <= IDS
        assert len(page["short"]) == 3 and len(page["what_if"]) >= 3
        check_questions_and_reading(page)


def test_every_live_agent_has_a_page_that_matches_its_threat_card():
    """learn/agents/<name>.yaml. One that is switched off may have a page too. A card reviewed since then means the page needs reading again."""
    cards = yaml.safe_load((ROOT / "config/agent-threats.yaml").read_text())["agents"]
    assert {a.name for a in REGISTRY.agents.values() if a.live} <= set(DATA["agents"]) <= set(REGISTRY.agents)
    assert not set(DATA["agents"]) & (IDS | set(DATA["topics"]))
    for name, page in DATA["agents"].items():
        assert page["id"] == name
        for section in ("name", "title", "what", "about", "reads", "worst", "steps", "decisions", "what_if"):
            assert page.get(section), f"{name} has no {section}"
        assert set(page["about"]) <= IDS
        assert len(page["short"]) == 3 and len(page["what_if"]) >= 3
        assert str(page["card"]) == str(cards[name]["reviewed"])


def test_every_container_and_background_job_is_on_the_components_view():
    """learn/views/components.yaml (B326). Add the new one, or take out the one that has gone."""
    view = DATA["views"]["components"]
    names = [c["name"] for c in DATA["containers"]]
    assert sorted(view["about"]) == sorted(names)
    assert {c["stack"] for c in DATA["containers"]} == set(view["stacks"])
    assert {lock for c in DATA["containers"] for lock in c["locks"]} <= set(view["locks"])
    assert all(c["pinned"] for c in DATA["containers"])
    jobs = [j["job"] for group in view["jobs"] for j in group["items"]]
    installed = [f.name.removesuffix(".plist.j2") for f in (ROOT / "mac/ansible/roles").glob("*/templates/*.plist.j2")]
    assert sorted(jobs) == sorted(installed)
    check_questions_and_reading(view)


def test_every_idea_points_at_real_pages_and_papers():
    """learn/concepts.yaml and learn/papers.yaml (B325)."""
    pages = IDS | set(DATA["topics"]) | set(DATA["agents"]) | set(DATA["views"])
    ideas = [i for g in DATA["concepts"]["groups"] for i in g["ideas"]]
    papers = [p["id"] for p in DATA["papers"]]
    assert len({i["name"] for i in ideas}) == len(ideas) and len(set(papers)) == len(papers)
    for idea in ideas:
        # A misspelt key would read as "not yet explained". YAML also turns a key called `on` into `true`.
        assert set(idea) <= {"name", "means", "pages", "brief", "papers", "domain"}, idea["name"]
        assert set(idea.get("pages", [])) | set(idea.get("brief", [])) <= pages, idea["name"]
        assert set(idea.get("papers", [])) <= set(papers), idea["name"]
    used = {p for i in ideas for p in i.get("papers", [])}
    assert set(papers) == used, f"listed and tied to no idea: {sorted(set(papers) - used)}"
    assert all(p["url"].startswith("https://") and p["used"] for p in DATA["papers"])


def test_every_paper_we_name_is_in_the_list():
    """A paper that shaped a decision, a setting or some code belongs in learn/papers.yaml."""
    files = [ROOT / "DECISIONS.md", *ROOT.glob("docs/**/*.md"), *ROOT.glob("config/**/*.yaml"), *ROOT.glob("src/**/*.py")]
    pattern = re.compile(r"arxiv(?:\.org/(?:abs|pdf|html)/| )(\d{4}\.\d{5})", re.IGNORECASE)
    named = {number for f in files for number in pattern.findall(f.read_text())}
    assert named and named <= {p["id"] for p in DATA["papers"]}, sorted(named - {p["id"] for p in DATA["papers"]})


def explained() -> set[str]:
    pages = [*DATA["pages"].values(), *DATA["topics"].values(), *DATA["agents"].values(), *DATA["views"].values(),
             DATA["concepts"]]
    return {d["id"] for g in pages for d in g["decisions"]} | {s["decision"] for g in pages for s in g.get("steps", [])}


def test_every_live_decision_is_explained_or_listed_as_plumbing():
    """A new decision needs a place in learn/ (B183): on a page, or, if it isn't explained, under
    `owns: left_out:` in its domain's file, with the reason and a plain name (B286)."""
    listed = [d for g in DATA["plumbing"]["groups"] for d in g["items"]]
    assert all(g["why"] for g in DATA["plumbing"]["groups"])
    assert len(set(listed)) == len(listed)
    live = set(DATA["states"])
    assert not live - explained() - set(listed), (
        f"not explained: {sorted(live - explained() - set(listed))}. Put each on a page in learn/, or under "
        "`owns: left_out:` and a reason in its domain's file in config/domains/")
    assert not set(listed) - live, f"no longer live: {sorted(set(listed) - live)}"
    assert not set(listed) & explained(), f"explained, so not plumbing: {sorted(set(listed) & explained())}"


def test_the_stored_answers_shown_are_marked_by_the_real_code():
    shown = [m for t in DATA["topics"].values() for m in t.get("marks", [])]
    raw = yaml.safe_load((build.LEARN / "topics/how-good.yaml").read_text())["marks"]
    assert [not m["failed"] for m in shown] == [r["answer"] == "good" for r in raw]
    assert {True, False} == {not m["failed"] for m in shown}


def test_everything_the_chaos_agent_tries_has_a_heading():
    groups = DATA["topics"]["locks-hold"]["attempts"]
    assert sum(len(g["what"]) for g in groups) == len(ATTEMPTS)


def test_the_strategy_settings_shown_are_the_ones_a_test_may_change():
    shown = [d["id"] for d in DATA["topics"]["idea-to-trade"]["dials"]]
    assert shown == list(backtest.RANGES) == list(DATA["dials"])


def test_the_readme_says_the_same_as_the_learning_area():
    """Run `python -m agent_platform.learning.build --readme` after changing learn/map.yaml."""
    readme = build.README.read_text()
    assert build.with_block(readme) == readme
    assert all(p["what"] in readme for p in PARTS if p["id"] != "you")


def test_what_a_part_or_an_agent_is_for_is_written_only_in_its_domains_file():
    """The map and the agent pages give where a thing sits and how it works. What it is for comes from config/domains/."""
    raw = yaml.safe_load((ROOT / "learn/map.yaml").read_text())["parts"]
    assert not any({"what", "without"} & set(p) for p in raw)
    assert not any("what" in yaml.safe_load(f.read_text()) for f in (ROOT / "learn/agents").glob("*.yaml"))
    assert all(p["what"] and p["without"] for p in PARTS) and all(a["what"] for a in DATA["agents"].values())


def test_only_live_decisions_are_explained():
    used = {d for p in PARTS for d in p["decisions"]} | explained()
    assert used <= set(DATA["states"]), f"superseded or missing: {sorted(used - set(DATA['states']))}"


def test_the_rules_shown_are_the_registrys():
    assert {p["name"] for p in DATA["policies"]} == {a.name for a in REGISTRY.agents.values() if a.live}
    assert not re.search(r"\{[a-z_]+\}", json.dumps([DATA["map"], DATA["pages"], DATA["topics"], DATA["agents"]]))


def test_the_page_needs_no_network_and_no_text_can_break_out_of_it():
    page = build.page(build.content())
    assert not re.search(r"<(script|link|img|iframe)[^>]+(src|href)=", page)
    assert "fetch(" not in page and "@import" not in page
    assert build.page({"x": "</script><script>alert(1)"}).count("</script>") == page.count("</script>")


BROKERED = registry_mod.parse({
    **yaml.safe_load((ROOT / "config/agents.yaml").read_text()),
    "broker_gateway": {"live": True, "max_orders_per_day": 0, "max_quantity": {}},
})


@pytest.mark.parametrize("registry", [REGISTRY, BROKERED], ids=["today", "broker_gateway"])
def test_try_it_answers_match_the_real_policy(tmp_path, registry):
    opa = shutil.which("opa")
    if opa is None:
        if os.environ.get("CI"):
            pytest.fail("opa must be installed in CI (scripts/install-ci-tools.sh)")
        pytest.skip("opa not installed (brew install opa)")
    cases, expected = [], []
    conditions = {c: reply for c, (_, reply) in gateway.CONDITIONS.items() if reply is not None}
    # A switched-off agent and a stranger never get past Envoy, but OPA must refuse them too.
    names = [c["id"] for c in gateway.callers(registry)]
    for name, request, (condition, reply) in itertools.product(names, gateway.REQUESTS, conditions.items()):
        tunnel = request.method == "CONNECT"
        cases.append({"switch": reply, "input": {
            "attributes": {
                "source": {"principal": f"spiffe://platform/agent/{name}"},
                "destination": {"address": {"socketAddress": {"portValue": request.port}}},
                "request": {"http": {
                    "method": request.method,
                    "host": f"{request.target}:443" if tunnel else "appliance",
                    "path": "" if tunnel else request.target,
                }},
            },
            "parsed_body": {"model": request.model},
        }})
        expected.append(gateway.answer(registry, name, request, condition)["gate"] == 3)
    (tmp_path / "data.json").write_text(json.dumps({**render.opa_data(registry), "cases": cases}))
    (tmp_path / "ask.rego").write_text(
        "package ask\n\nimport rego.v1\n\nanswers := [a | some c in data.cases; "
        "a := data.appliance.authz.allow with input as c.input with http.send as c.switch]\n")
    out = subprocess.run(
        [opa, "eval", "--format=json", "-d", str(tmp_path), "-d", str(ROOT / "mac/appliance/policy/appliance.rego"),
         "data.ask.answers"], capture_output=True, text=True, check=True).stdout
    answers = json.loads(out)["result"][0]["expressions"][0]["value"]
    assert len(answers) == len(cases) > 0
    assert True in answers and False in answers
    assert answers == expected


def test_the_mac_gets_the_page_built_from_its_own_checkout():
    ansible = ROOT / "mac" / "ansible"
    make, put = yaml.safe_load((ansible / "roles" / "learning" / "tasks" / "main.yml").read_text())
    argv = make["ansible.builtin.command"]["argv"]
    printed = subprocess.run([sys.executable, *argv[1:]], capture_output=True, text=True, check=True,
                             env={"PYTHONPATH": str(ROOT / "src"), "PATH": ""}).stdout
    assert printed == build.page(build.content()) + "\n"
    file = put["ansible.builtin.copy"]
    assert (file["owner"], file["mode"]) == ("root", "0644")


def test_every_domain_file_has_a_page() -> None:
    pages = {d["id"]: d for d in build.content()["domains"]}
    assert set(pages) == {p.stem for p in (ROOT / "config/domains").glob("*.yaml")}
    for page in pages.values():
        assert page["parts"] and page["principles"] and page["today"], page["id"]
        assert {x["id"] for x in page["depends"]} <= set(pages), page["id"]


PATHS = {d["id"]: d["path"] for d in DATA["domains"] if d["path"]}


def test_the_way_through_a_domain_covers_its_pages_and_ideas():
    """learn/domains/<id>.yaml: subjects in order, each with its pages, its ideas and something to watch."""
    assert set(PATHS) == {f.stem for f in (ROOT / "learn/domains").glob("*.yaml")} >= {"local-model"}
    ideas = {i["name"]: i for g in DATA["concepts"]["groups"] for i in g["ideas"]}
    pages = {**DATA["pages"], **DATA["topics"], **DATA["agents"]}
    homes = [(name, i) for name, path in PATHS.items() for s in path["subjects"] for i in s["ideas"]]
    assert len({i for _, i in homes}) == len(homes), "an idea has one home"
    for name, path in PATHS.items():
        assert set(path) == {"id", "start", "subjects"} and path["id"] == name
        for s in path["subjects"]:
            assert set(s) == {"name", "what", "pages", "ideas", "watch"} and s["pages"] and s["watch"], s["name"]
            assert set(s["pages"]) <= set(pages), s["name"]
            for idea in s["ideas"]:
                assert set(ideas[idea].get("pages", [])) & set(s["pages"]), f"no page of {s['name']!r} explains {idea!r}"
                assert ideas[idea].get("domain", name) == name, idea
            for w in s["watch"]:
                assert set(w) == {"title", "by", "url", "minutes", "why"} and w["url"].startswith("https://")
    [models] = [g for g in DATA["concepts"]["groups"] if g["name"] == "AI models"]
    assert {i["name"] for i in models["ideas"]} <= {i for name, i in homes if name == "local-model"}


def test_a_way_through_for_no_domain_is_refused():
    with pytest.raises(ValueError, match="no domain"):
        build.with_paths([{"id": "gateway"}], build.facts(REGISTRY))


def headings(page):
    """Every heading, question and word a page teaches something under."""
    found = [x.get(key) for part in ("short", "inside", "steps", "decisions", "what_if", "deeper", "words")
             for x in page.get(part, []) for key in ("heading", "name", "question", "q", "word")]
    return {f for f in found if f}


def test_every_point_to_explain_is_taught_by_a_page_and_belongs_to_an_idea_of_that_domain():
    """learn/explainers/<topic>.yaml. Marking someone down for what no page teaches would be unfair."""
    topics = build.explainer_files(build.facts(REGISTRY))
    ideas = {i["name"]: i for g in DATA["concepts"]["groups"] for i in g["ideas"]}
    pages = {**DATA["pages"], **DATA["topics"], **DATA["agents"]}
    domains = {d["id"] for d in DATA["domains"]}
    assert {i["domain"] for i in ideas.values() if "domain" in i} <= domains
    for topic in topics:
        assert set(topic) == {"id", "domain", "name", "ask", "points"} and topic["domain"] in domains
        assert (ROOT / f"learn/explainers/{topic['id']}.yaml").exists()
        assert 1 < len(topic["points"]) <= explainers.MOST_POINTS
        assert len({p["id"] for p in topic["points"]}) == len(topic["points"])
        for point in topic["points"]:
            assert set(point) == {"id", "idea", "name", "says", "page", "at"}, point["id"]
            assert ideas[point["idea"]]["domain"] == topic["domain"], point["id"]
            assert point["page"] in ideas[point["idea"]]["pages"], point["id"]
            assert point["at"] in headings(pages[point["page"]]), f"{point['page']} has nothing called {point['at']!r}"
    asked = {p["idea"] for t in topics for p in t["points"]}
    assert {n for n, i in ideas.items() if "domain" in i} == asked, "an idea with a home has a point, and the other way round"


def test_the_learning_page_does_not_give_the_points_away():
    page = build.page(DATA)
    assert DATA["explainers"] and "#explain=" in page
    assert not [p["id"] for t in build.explainer_files(build.facts(REGISTRY)) for p in t["points"] if p["says"] in page]


def test_each_check_says_what_a_failure_does():
    held = build.checks()
    assert len(held["items"]) == len(loops.register(ROOT)) and held["tested"] and held["reviewed"]
    fails = {c["what"]: c["fails"] for c in held["items"]}
    assert fails["What Claude costs"] == "Telegram at once or the daily digest"
    assert fails["No secret anywhere in the history"] == "Nothing merges"
    assert fails["Memory limits against what is used"] == "The daily digest"
    assert fails["Whether ops judged an urgent alert correctly"] == "Nothing yet"
    assert fails["What you can explain from memory"] == "Waits for you"
    assert fails["Whether the tests notice faults in risky code"] == "Advice for now"
    blocks = yaml.safe_load((ROOT / "config/fault-check.yaml").read_text())["blocks_from"]
    [acts] = [c["acts"] for c in held["items"] if c["what"] == "Whether the tests notice faults in risky code"]
    assert f"{blocks.day} {blocks:%B %Y}" in acts
