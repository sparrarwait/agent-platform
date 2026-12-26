"""The model scout: what it reads, what code decides, and its monthly run (decision B218)."""

from __future__ import annotations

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
from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.model_scout import __main__ as entry
from agent_platform.agents.model_scout import jobs, sources
from agent_platform.agents.web import SiteError
from agent_platform.host import model_scout as host
from agent_platform.identity.registry import load
from agent_platform.journal import Journal
from agent_platform.reporting.export import MAX_PAYLOAD_BYTES

ROOT = Path(__file__).resolve().parent.parent
ME = load().agents["model-scout"]
CONFIG = jobs.load_config(ROOT / "config" / "model-scout.yaml")
KNOWN, USING = jobs.known_models(ROOT / "config" / "models.yaml")
NOW = datetime(2027, 1, 2, 10, 5, tzinfo=UTC)
CARD = "---\nlicense: mit\n---\n# Nova\n<p>Nova is good at summaries.</p> It follows instructions 12% better than before.\n" + "More words. " * 20
SUPPORTED = """| Model | MLX | PyTorch MPS | Kernel | Example checkpoint |
| --- | --- | --- | --- | --- |
| Qwen3 | ✅ | 🔵 | GQA | `Qwen/Qwen3-0.6B` |
| Qwen3.5 / 3.6 (dense and MoE) | ✅ | | Hybrid | `mlx-community/x` |
| Nova 2 | 🔵 | | GQA | `x/nova` |
| Gemma 4 | ✅ | | GQA | `x/gemma` |
| Phi-4-mini | ✅ | | GQA | `x/phi` |
| GLM-4.5 | Not verified | | GQA | — |
| Qwen3-Embedding | 🔵 | | `pooling` / `embed` | `x/embed` |
"""
CHANGES = """# Changelog
## [0.31.0] — 2026-12-20
### New Evals
- LongFacts: finds facts in long texts.
- ChemLab: plans chemistry experiments.
### Existing Evals
- IFEval (v4-A): a fix.
## [0.10.0] — 2026-01-01
### New Evals
- OldOne: too old to be news.
"""


def model(name, days=10, licence="apache-2.0", base=None, **more):
    tags = ["mlx", f"license:{licence}", "4-bit", f"base_model:{base or 'maker/' + name}", f"base_model:quantized:{base or 'maker/' + name}"]
    return {"id": f"mlx-community/{name}", "tags": tags, "downloads": 5, "createdAt": (NOW - timedelta(days=days)).isoformat(), **more}


class FakeWeb:
    def __init__(self):
        self.asked, self.sizes = [], {}
        self.models = [model("Nova-2-4B-4bit"), model("Qwen3.6-9B-4bit"), model("Nova-2-8B-4bit")]
        self.pages = {sources.SUPPORTED: SUPPORTED, sources.TESTS: CHANGES}

    def __call__(self, url):
        self.asked.append(url)
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        if page is not None:
            return page
        if "/api/models?" in url:
            return json.dumps(self.models)
        if "/api/models/" in url:
            if "/tree/main" in url:  # the files as they are now, which is what a download takes
                name = url.split("/tree/main")[0].rsplit("/", 1)[1]
                return json.dumps([{"type": "directory", "size": 0}, {"type": "file", "size": self.sizes.get(name, 3_100_000_000)}])
            return json.dumps({"usedStorage": 99_000_000_000, "gated": False})  # every version ever uploaded
        return CARD


@pytest.fixture
def world():
    appliance = FakeAppliance()
    appliance.now, appliance.web = NOW, FakeWeb()
    appliance.said = {"About which": "?", "What does its maker": "The maker says it follows instructions 12% better.",
                      "worth a trial": json.dumps({"choose": [{"id": "M2", "why": "A newer family that is good at summaries."}]}),
                      "fit our agents": '{"choose": ["T1"]}'}
    chat = appliance.chat

    def answer(body):
        shown = body["messages"][1]["content"]
        appliance.answers["local"] = next(a for k, a in appliance.said.items() if k in shown)
        return chat(body)
    appliance.chat = answer
    return appliance


def run(world, **config):
    jobs.Scout(world, world.web, replace(CONFIG, **config), context.load(), ROOT / "prompts", KNOWN, USING,
               clock=lambda: world.now, log=lambda _: None).run()
    return world.kinds(jobs.REPORT)[-1]


# --- what the agent may do -----------------------------------------------------------------------------------


def test_it_can_read_two_sites_and_write_its_own_journal_and_nothing_more(world):
    run(world)
    assert {a.split("/")[2] for a in world.web.asked} == set(ME.egress)
    assert (ME.services, ME.broker, ME.claude_budget_usd_month, ME.permission_level) == (("journal-own",), False, 0, 0)
    assert context.load().agents["model-scout"].input_tokens["claude"] == 0
    assert {b["model"] for b in world.bodies} == {"local"}


def test_it_is_switched_off_until_chris_agrees():
    assert not ME.live and yaml.safe_load((ROOT / "config/agent-threats.yaml").read_text())["agents"]["model-scout"]["before_live"]


def test_a_suggestion_only_ever_reaches_the_report(world):
    run(world)
    assert {e["kind"] for e in world.journal} == {"model_scout.local_call", jobs.REPORT}
    own = {ROOT / "src/agent_platform/host/model_scout.py", *(ROOT / "src/agent_platform/agents/model_scout").glob("*.py")}
    readers = [p for p in [*(ROOT / "src").rglob("*.py"), *(ROOT / "infra").rglob("*.sql")] if p not in own and "model_scout" in p.read_text()]
    assert readers == [ROOT / "infra/oci/reporting/app.sql"], "only the reporting app shows it"


@pytest.mark.parametrize("change", [{"publisher": "a/b"}, {"newest_days": 5}, {"largest_gb": 20}, {"smallest_gb": 9},
                                    {"licences": []}, {"not_for_us": ["Bad Word"]}, {"extra": 1}])
def test_a_mistake_in_the_config_is_refused(tmp_path, change):
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load((ROOT / "config/model-scout.yaml").read_text()) | change))
    with pytest.raises(jobs.ConfigError):
        jobs.load_config(path)


def test_the_container_stops_when_the_agent_is_switched_off(monkeypatch, capsys):
    monkeypatch.setattr(entry.registry, "load", lambda _: replace(load(), agents={"model-scout": replace(ME, live=False)}))
    assert entry.main([]) == 1 and "switched off" in capsys.readouterr().err


# --- what code decides ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "family"), [
    ("Qwen3-8B-4bit", "Qwen3"), ("Qwen3.5-4B-MLX-4bit", "Qwen3.5"), ("Qwen3.6-9B", "Qwen3.6"), ("Qwen3.7-9B", None),
    ("Qwen30-9B", None), ("gemma-4-e4b-it", "Gemma 4"), ("unsloth-gemma-4-e4b", "Gemma 4"), ("gemma-4.1-e4b", None),
    ("Phi-4-mini-instruct", "Phi-4-mini"), ("supernova-2-4B", None), ("GLM-4.5-Air", None),
])
def test_a_models_family_comes_from_the_lists_own_names(name, family):
    found = sources.family_of(f"mlx-community/{name}", sources.families(lambda _: SUPPORTED))
    assert (found.name if found else None) == family


@pytest.mark.parametrize(("bad", "reason"), [
    (model("Nova-2-4B-old", days=200), "not new"),
    (model("Nova-2-4B-x", licence="other"), "the licence"),
    (model("Nova-2-Coder-4B"), "made for something else"),
    (model("Mystery-4B"), "not supported by our model software"),
    (model("Nova-2-70B"), "the wrong size"),
    (model("Nova-2-big"), "the wrong size"),
])
def test_code_drops_what_cannot_be_used(world, bad, reason):
    world.web.models, world.web.sizes["Nova-2-big"] = [bad, model("Qwen3.6-9B-4bit")], 9_000_000_000
    report = run(world)
    assert [c["model"] for c in report["candidates"]] == ["mlx-community/Qwen3.6-9B-4bit"]
    assert report["dropped"] == {reason: 1}


def test_a_model_in_the_registry_is_not_offered_again(world):
    world.web.models = [model("Qwen3.5-4B-MLX-4bit"), model("Nova-2-4B-4bit")]
    assert run(world)["dropped"] == {"already in the registry": 1}


def test_two_copies_of_one_model_are_offered_once(world):
    world.web.models = [model("Nova-2-4B-4bit", base="n/Nova"), model("Nova-2-4B-OptiQ-4bit", base="n/Nova")]
    report = run(world)
    assert len(report["candidates"]) == 1 and report["dropped"] == {"another copy of the same model": 1}


def test_a_busy_month_is_held_to_its_limit(world):
    world.web.models = [model(f"Nova-2-4B-v{n}") for n in range(30)]
    report = run(world)
    assert len(report["candidates"]) == CONFIG.most_read and report["dropped"] == {"not read, too many this month": 18}
    assert len(json.dumps(report)) < MAX_PAYLOAD_BYTES
    worst = {**report, "candidates": [c | {"about": "x" * 450, "why": "x" * 450} for c in report["candidates"]],
             "tests": [{"line": "x" * 240, "picked": False}] * jobs.MOST_LINES, "problems": ["x" * 200] * 20}
    assert len(json.dumps(worst)) < MAX_PAYLOAD_BYTES


# --- what the Mac's model does -----------------------------------------------------------------------------------


def test_each_page_is_read_alone_by_the_macs_own_model(world):
    run(world)
    cards = [b["messages"][1]["content"] for b in world.bodies if "What does its maker" in b["messages"][1]["content"]]
    assert len(cards) == 3 and all(c.count("## ") == 1 for c in cards)
    assert "Nova is good at summaries." in cards[0] and "<p>" not in cards[0] and "license: mit" not in cards[0]


def test_the_report_holds_the_whole_list_and_the_suggestions(world):
    report = run(world)
    assert [(c["model"].split("/")[1], c["picked"]) for c in report["candidates"]] == [
        ("Nova-2-4B-4bit", False), ("Qwen3.6-9B-4bit", True), ("Nova-2-8B-4bit", False)]
    assert report["candidates"][0]["experimental"] is True and report["candidates"][0]["size_gb"] == 3.1
    assert report["candidates"][1]["why"] and "The maker says" in report["candidates"][1]["about"]
    assert [t for t in report["tests"] if t["picked"]] == [{"line": "LongFacts: finds facts in long texts.", "picked": True}]
    assert len(report["tests"]) == 2 and report["problems"] == []


def test_a_made_up_number_is_dropped(world):
    world.said["What does its maker"] = "The maker says it is 40% better."
    world.said["worth a trial"] = json.dumps({"choose": [{"id": "M1", "why": "It is 99% better."}]})
    first = run(world)["candidates"][0]
    assert (first["about"], first["picked"], first["why"]) == ("", True, "")


@pytest.mark.parametrize("answer", [
    "M1 looks good", '{"choose": "M1"}', '{"choose": ["M1"]}', '{"choose": [{"id": "M9", "why": "x"}]}', '{"best": []}',
    json.dumps({"choose": [{"id": f"M{n}", "why": "x"} for n in (1, 2, 3)]}),
])
def test_a_malformed_choice_suggests_nothing(world, answer):
    world.said["worth a trial"] = answer
    report = run(world)
    assert len(report["candidates"]) == 3 and not any(c["picked"] for c in report["candidates"])
    assert report["problems"][0].startswith("no suggestion")


# --- trouble --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("url", "page"), [(sources.SUPPORTED, "Moved."), (sources.TESTS, "<html>")])
def test_a_page_that_makes_no_sense_is_the_sites_trouble(world, url, page):
    world.web.pages[url] = page
    if url == sources.TESTS:  # the models are still worth reporting
        assert run(world)["problems"] == ["Inspect Evals: the change log has changed its form"]
        return
    with pytest.raises(SiteError):
        run(world)
    assert not world.kinds(jobs.REPORT)


@pytest.mark.parametrize("answer", ["not json", "{}", "[]", '[{"id": "mlx-community/x"}]'])
def test_a_list_in_another_form_is_never_guessed_at(answer):
    with pytest.raises(SiteError):
        sources.listed(lambda _: answer, "mlx-community")


def test_the_kill_switch_or_a_missing_model_stops_the_run(world):
    world.down.add("local")
    with pytest.raises(ApplianceError):
        run(world)
    assert not world.kinds(jobs.REPORT)


# --- once a month, from the Mac ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("now", "due"), [
    (NOW, datetime(2027, 1, 2, 10, tzinfo=UTC)), (datetime(2027, 1, 2, 9, 59, tzinfo=UTC), datetime(2026, 12, 2, 10, tzinfo=UTC)),
    (datetime(2027, 6, 30, tzinfo=UTC), datetime(2027, 6, 2, 9, tzinfo=UTC)),
])
def test_it_is_due_on_the_second_by_uk_clocks(now, due):
    assert jobs.last_due(now) == due


def test_the_mac_starts_it_once_a_month_and_believes_only_the_journal(tmp_path, world):
    report = run(world)
    before = len(world.bodies)
    run(world)
    assert len(world.bodies) == before, "one that is already written isn't written again"
    with Journal(tmp_path / "j.db") as journal:
        def works():
            journal.append(host.SCOUT, jobs.REPORT, report, at=NOW.isoformat(timespec="microseconds"))
            return 0
        never = lambda: pytest.fail("it started")  # noqa: E731
        assert host.check(journal, lambda: True, never, lambda: NOW)[0] == 1
        assert host.check(journal, lambda: False, lambda: 0, lambda: NOW) == (1, "FAILED  no report was written (exit code 0)")
        assert host.check(journal, lambda: False, works, lambda: NOW) == (0, "3 models passed the checks, 1 suggested for a trial")
        assert host.check(journal, lambda: False, never, lambda: NOW + timedelta(days=20)) == (0, "already done this month")


def test_the_mac_starts_nothing_while_it_is_switched_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(host.registry, "load", lambda _: replace(load(), agents={"model-scout": replace(ME, live=False)}))
    monkeypatch.setattr(host, "start_container", lambda *_: pytest.fail("it started"))
    args = [x for n in ("registry", "journal", "killswitch", "agents-dir") for x in (f"--{n}", str(tmp_path / n))]
    assert host.main(args) == 0 and "switched off" in capsys.readouterr().out


def test_launchd_and_the_container_agree_that_it_runs_once_a_month():
    text = (ROOT / "mac/ansible/roles/agents/templates/model-scout.plist.j2").read_text()
    plist = plistlib.loads(re.sub(r"\{\{.*?\}\}", "x", text).encode())
    assert plist["StartCalendarInterval"] == {"Day": jobs.RUN_DAY, "Hour": jobs.RUN_HOUR_UK, "Minute": 0}
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] == {"SuccessfulExit": False} and plist["ThrottleInterval"] == 3600
    assert plist["ProgramArguments"][4] == "agent_platform.host.model_scout"
    service = yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]["model-scout"]
    assert service["profiles"] == ["monthly"] and service["restart"] == "no", "only the monthly job starts it"
