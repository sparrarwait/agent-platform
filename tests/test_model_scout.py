"""The model scout: what it reads, what code decides, and its monthly run (decision B218)."""

from __future__ import annotations

import json
import plistlib
import re
import urllib.parse
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from test_ops_agent import FakeAppliance

from agent_platform import context
from agent_platform.agents import one_run
from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.model_scout import __main__ as entry
from agent_platform.agents.model_scout import field, jobs, sources
from agent_platform.agents.web import SiteError
from agent_platform.host import model_scout as host
from agent_platform.host import scout_page
from agent_platform.identity.registry import load
from agent_platform.journal import Journal
from agent_platform.models import compare
from agent_platform.reporting.export import MAX_PAYLOAD_BYTES

ROOT = Path(__file__).resolve().parent.parent
ME = load().agents["model-scout"]
LIVE = jobs.load_config(ROOT / "config" / "model-scout.yaml")
CONFIG = replace(LIVE, survey_live=False)  # its reading has tests of its own, in test_model_research.py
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


def entry_of(name, billions=8.0, days=10, licence="apache-2.0", tags=(), **more):
    """A model as Hugging Face lists it."""
    return {"id": name, "tags": [f"license:{licence}", *tags], "downloads": 5, "createdAt": (NOW - timedelta(days=days)).isoformat(),
            "safetensors": {"total": int(billions * 1e9)}, "gated": False, **more}


def copy_of(base, name, kind="mlx", relation="quantized:"):
    return entry_of(name, tags=[kind, f"base_model:{base}", f"base_model:{relation}{base}"])


class FakeWeb:
    """Hugging Face, holding originals, the copies people made of each, and the size of each copy."""

    def __init__(self):
        self.asked, self.sizes, self.copies, self.originals = [], {}, {}, []
        self.pages = {sources.SUPPORTED: SUPPORTED, sources.TESTS: CHANGES}
        for name in ("Nova-2-4B", "Qwen3.6-9B", "Nova-2-8B"):
            self.add(entry_of(f"maker/{name}", 4.0 if "4B" in name else 9.0))

    def add(self, original, gb=3.1, people=("ann", "bob")):
        """An original with one 4-bit copy from each of these people."""
        self.originals.append(original)
        name = original["id"]
        self.copies[name] = [copy_of(name, f"{who}/{name.split('/')[1]}-4bit") for who in people]
        self.sizes |= {c["id"]: gb for c in self.copies[name]}

    def __call__(self, url):
        self.asked.append(url)
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        if page is not None:
            return page
        asked = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(asked.query))
        everything = [c for held in self.copies.values() for c in held]
        if asked.path == "/api/models":
            if "author" in query:
                return json.dumps([c for c in everything if c["id"].startswith(query["author"] + "/")])
            if "filter" in query:
                base = query["filter"].removeprefix("base_model:quantized:")
                return json.dumps([c for c in self.copies.get(base, []) if query["filter"] in c["tags"]])
            return json.dumps(self.originals)
        name = asked.path.removeprefix("/api/models/")
        if name.endswith("/tree/main"):
            size = self.sizes[name.removesuffix("/tree/main")]
            files = size if isinstance(size, dict) else {"model.safetensors": size - 0.1, "tokenizer.json": 0.1}
            return json.dumps([{"type": "directory", "path": "x", "size": 0}]
                              + [{"type": "file", "path": p, "size": int(gb * 1e9)} for p, gb in files.items()])
        if asked.path.startswith("/api/models/"):
            held = next((m for m in [*self.originals, *everything] if m["id"] == name), None)
            if held is None:
                raise SiteError(f"huggingface.co: HTTP 404 for {name}")
            return json.dumps(held)
        return CARD


@pytest.fixture
def world():
    appliance = FakeAppliance()
    appliance.now, appliance.web, appliance.known = NOW, FakeWeb(), []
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
    """One run, and the monthly report if it wrote one."""
    jobs.Scout(world, world.web, replace(CONFIG, **config), context.load(), ROOT / "prompts", world.known, USING,
               clock=lambda: world.now, log=lambda _: None).run()
    return next(iter(world.kinds(jobs.REPORT)[-1:]), None)


def rows(world):
    newest = world.kinds(jobs.MAP)[-1]["run"]
    return {m["n"]: m for p in world.kinds(jobs.ROWS) if p["run"] == newest for m in p["models"]}


# --- what the agent may do -----------------------------------------------------------------------------------


def test_it_can_read_two_sites_and_write_its_own_journal_and_nothing_more(world):
    run(world)
    assert {a.split("/")[2] for a in world.web.asked} == set(ME.egress)
    assert (ME.services, ME.broker, ME.claude_budget_usd_month, ME.permission_level) == (("journal-own",), False, 0, 0)
    assert context.load().agents["model-scout"].input_tokens["claude"] == 0
    assert {b["model"] for b in world.bodies} == {"local"}


def test_it_is_on_as_chris_agreed_and_still_has_no_claude_budget():
    assert ME.live and ME.claude_budget_usd_month == 0


def test_a_suggestion_only_ever_reaches_the_report(world):
    run(world)
    assert {e["kind"] for e in world.journal} == {"model_scout.local_call", jobs.REPORT, jobs.MAP, jobs.ROWS}
    own = {ROOT / "src/agent_platform/host/model_scout.py", *(ROOT / "src/agent_platform/agents/model_scout").glob("*.py")}
    readers = [p for p in [*(ROOT / "src").rglob("*.py"), *(ROOT / "infra").rglob("*.sql")] if p not in own
               and re.search(r"model_scout(?:\.(?:report|map|field|research|jobs)\b| import .*jobs)", p.read_text())]
    assert readers == [ROOT / "infra/oci/reporting/app.sql"], "only the reporting app shows it"


@pytest.mark.parametrize("change", [
    {"newest_days": 5}, {"licences": []}, {"not_for_us": ["Bad Word"]}, {"extra": 1}, {"map": {}}, {"map": {"fits_gb": 11}},
    {"map": {"near_gb": 40}}, {"map": {"most_models": 900}}, {"map": {"follow": "unsloth"}}, {"map": {"cannot_use": {"x/*": ""}}}])
def test_a_mistake_in_the_config_is_refused(tmp_path, change):
    path = tmp_path / "c.yaml"
    good = yaml.safe_load((ROOT / "config/model-scout.yaml").read_text())
    if change.get("map"):
        change = {"map": good["map"] | change["map"]}
    path.write_text(yaml.safe_dump(good | change))
    with pytest.raises(jobs.ConfigError):
        jobs.load_config(path)


def test_the_container_stops_when_the_agent_is_switched_off(monkeypatch, capsys):
    monkeypatch.setattr(one_run.registry, "load", lambda _: replace(load(), agents={"model-scout": replace(ME, live=False)}))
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


@pytest.mark.parametrize(("bad", "gb", "reason"), [
    (entry_of("maker/Nova-2-4B-old", 4, days=200), 3, "not new"),
    (entry_of("maker/Nova-2-4B-x", 4, licence="other"), 3, "the licence"),
    (entry_of("maker/Mystery-4B", 4), 3, "not supported by our model software"),
    (entry_of("maker/Nova-2-70B", 70), 35, "too big today"),
])
def test_code_drops_what_cannot_be_used(world, bad, gb, reason):
    world.web = FakeWeb()
    world.web.originals = world.web.originals[1:2]
    world.web.add(bad, gb)
    report = run(world)
    assert [c["model"] for c in report["candidates"]] == ["ann/Qwen3.6-9B-4bit"]
    assert report["dropped"] == {reason: 1}


def test_a_model_in_the_registry_is_not_offered_again(world):
    world.known = [jobs.Known("nova", "ann/Nova-2-4B-4bit", "")]
    report = run(world)
    assert report["dropped"] == {"already in the registry": 1} and len(report["candidates"]) == 2
    assert rows(world)["maker/Nova-2-4B"]["reg"] == ["nova"]


def test_a_busy_month_is_held_to_its_limit(world):
    world.web.originals = []
    for n in range(30):
        world.web.add(entry_of(f"maker/Nova-2-4B-v{n}", 4))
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
        field.popular(lambda _: answer)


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


def test_the_mac_starts_what_is_due_and_believes_only_the_journal(tmp_path, world):
    run(world)
    before = len(world.journal)
    run(world)
    assert len(world.journal) == before, "what is already written isn't written again"
    shown = []
    with Journal(tmp_path / "j.db") as journal:
        def works(*kinds):
            for e in world.journal:
                if e["kind"] in kinds:
                    journal.append(host.SCOUT, e["kind"], e["payload"], at=NOW.isoformat(timespec="microseconds"))
            return 0
        never = lambda: pytest.fail("it started")  # noqa: E731
        check = lambda engaged, start, now=NOW: host.check(journal, lambda: engaged, start, shown.append, lambda: now)  # noqa: E731
        assert check(True, never)[0] == 1
        assert check(False, lambda: 0) == (1, "FAILED  no map or report was written (exit code 0)") and not shown
        assert check(False, lambda: works(jobs.ROWS, jobs.MAP)) == (1, "FAILED  no report was written (exit code 0)")
        assert len(shown) == 1, "the map is shown even when the report failed"
        assert check(False, lambda: works(jobs.REPORT)) == (0, "3 models on the map, 0 moved, and the page is built")
        assert check(False, never) == (0, "nothing is due, so only the page was built again") and len(shown) == 3
        assert check(False, lambda: 0, NOW + timedelta(days=31)) == (1, "FAILED  no map or report was written (exit code 0)"), "the next month"


def test_a_report_without_the_lists_does_not_end_the_month_once_they_are_on(tmp_path, world):
    run(world, survey_live=False)
    before = len(world.kinds(jobs.REPORT))
    run(world, survey_live=False)
    assert len(world.kinds(jobs.REPORT)) == before
    with Journal(tmp_path / "j.db") as journal:
        for e in world.journal:
            journal.append(host.SCOUT, e["kind"], e["payload"], at=NOW.isoformat(timespec="microseconds"))
        check = lambda listing: host.check(journal, lambda: False, lambda: 0, lambda _: None, lambda: NOW, listing=listing)  # noqa: E731
        assert check(False)[0] == 0 and check(True) == (1, "FAILED  no report was written (exit code 0)")
    world.said["is this model for"] = "?"
    assert run(world, survey_live=True)["lists"] is True and len(world.kinds(jobs.REPORT)) == before + 1
    run(world, survey_live=True)
    assert len(world.kinds(jobs.REPORT)) == before + 1


def test_the_mac_starts_nothing_while_it_is_switched_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(host.registry, "load", lambda _: replace(load(), agents={"model-scout": replace(ME, live=False)}))
    monkeypatch.setattr(host, "start_container", lambda *_: pytest.fail("it started"))
    args = [x for n in ("registry", "journal", "killswitch", "agents-dir", "models", "page") for x in (f"--{n}", str(tmp_path / n))]
    assert host.main(args) == 0 and "switched off" in capsys.readouterr().out


def test_launchd_and_the_container_agree_on_when_it_runs():
    text = (ROOT / "mac/ansible/roles/agents/templates/model-scout.plist.j2").read_text()
    plist = plistlib.loads(re.sub(r"\{\{.*?\}\}", "x", text).encode())
    assert plist["StartCalendarInterval"] == {"Day": jobs.RUN_DAY, "Hour": jobs.RUN_HOUR_UK, "Minute": 0}
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] == {"SuccessfulExit": False} and plist["ThrottleInterval"] == 3600
    assert plist["ProgramArguments"][4] == "agent_platform.host.model_scout" and "{{ model_map_path }}" in text
    service = yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]["model-scout"]
    assert service["profiles"] == ["monthly"] and service["restart"] == "no", "only its own job starts it"
    settings = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())
    assert Path(settings["model_map_path"]).parent == Path(settings["field_map_path"]).parent, "the playbook makes that folder"


# --- the map (B423) ------------------------------------------------------------------------------------------------------


QWEN38 = "Qwen/Qwen3.8-27B"


def test_a_big_model_squeezed_by_somebody_else_is_found(world):
    """The one the old scout missed: tagged as tuned and not as squeezed, by one publisher, 27.8 billion weights."""
    world.web.pages[sources.SUPPORTED] = SUPPORTED + "| Qwen3.8 | ✅ | | Hybrid | `x/y` |\n"
    world.web.add(entry_of(QWEN38, 27.8), 15.6)
    bonsai = copy_of(QWEN38, "prism-ml/Ternary-Bonsai-2.5-27B-mlx-2bit", relation="finetune:")
    world.web.copies[QWEN38].append(bonsai)
    world.web.sizes[bonsai["id"]] = 8.6
    world.known = [jobs.Known("ternary-bonsai-2.5-27b", bonsai["id"], "")]
    run(world)
    row = rows(world)[QWEN38]
    assert (row["g"], row["reg"], row["cs"][0][:2]) == ("might", ["ternary-bonsai-2.5-27b"], [bonsai["id"], 8.6])
    assert "squeezed hard" in row["why"] and "ternary" in row["ms"]


def test_a_model_needs_copies_from_two_people_or_a_place_in_the_registry(world):
    world.web.add(entry_of("maker/Nova-2-6B", 6), people=("ann",))
    world.web.add(entry_of("maker/Nova-2-7B", 7), people=("ann",))
    world.known = [jobs.Known("seven", "maker/Nova-2-7B", "")]
    run(world)
    assert "maker/Nova-2-7B" in rows(world) and "maker/Nova-2-6B" not in rows(world)


@pytest.mark.parametrize("left_out", [
    entry_of("maker/Nova-2-old", days=400), entry_of("maker/Nova-2-tiny", 0.5), entry_of("maker/Nova-2-Coder-4B"),
    entry_of("maker/Nova-2-4B-uncensored"), entry_of("maker/Nova-2-gated", gated="manual"), entry_of("maker/Nova-2-INT4"),
    entry_of("ann/Nova-2-copy", tags=["mlx", "base_model:quantized:maker/Nova-2-4B"]), entry_of("maker/none", safetensors=None),
], ids=lambda e: e["id"])
def test_what_never_joins_the_map(world, left_out):
    world.web.add(left_out)
    run(world)
    assert len(rows(world)) == 3


COPY = field.Copy("ann/x", 5.0, "MLX", 4, "")
FULL, EARLY = sources.Family("Nova 2", False), sources.Family("Nova 2", True)


@pytest.mark.parametrize(("billions", "copies", "family", "by_base", "sibling", "group"), [
    (8, [COPY], FULL, False, None, "should"),
    (8, [COPY], EARLY, False, None, "might"),
    (8, [COPY], None, False, None, "might"),
    (8, [COPY], FULL, True, None, "might"),
    (27, [replace(COPY, size_gb=8.6, bits=2)], FULL, False, None, "might"),
    (27, [replace(COPY, size_gb=10.2, bits=2)], FULL, False, None, "might"),
    (27, [replace(COPY, size_gb=8.6, trouble="it needs software of its own")], FULL, False, None, "resize"),
    (27, [replace(COPY, size_gb=16)], FULL, False, None, "resize"),
    (56, [replace(COPY, size_gb=13.4)], FULL, False, None, "resize"),
    (56, [], FULL, False, 13.4, "resize"),
    (56, [replace(COPY, size_gb=28)], FULL, False, None, "never"),
    (2, [], None, False, None, "resize"),
    (700, [], FULL, False, None, "never"),
])
def test_code_sorts_every_model_into_one_of_four_groups(billions, copies, family, by_base, sibling, group):
    found, why, change = field.sort_into(billions, copies, family, by_base, CONFIG.rules, sibling)
    assert found == group and why and change


def test_a_size_is_the_whole_download_and_never_a_helper_file(world):
    web, entry = world.web, copy_of(QWEN38, "unsloth/Qwen3.8-27B-GGUF", "gguf")
    web.sizes[entry["id"]] = {"mmproj-F16.gguf": 1.0, "x-Q4_K_M-00001-of-00002.gguf": 9.0, "x-Q4_K_M-00002-of-00002.gguf": 8.0,
                              "x-UD-IQ2_M.gguf": 9.8, "x-TQ1.gguf": 6.0, "stub-Q2_K.gguf": 0.2}
    family = sources.Family("Qwen3.8", False)
    sized = lambda f=family: field.sized(web, entry, f, CONFIG.rules, 27.8)  # noqa: E731
    assert (sized().size_gb, sized().trouble) == (9.8, "")
    assert "this kind of file" in sized(EARLY).trouble
    del web.sizes[entry["id"]]["x-UD-IQ2_M.gguf"]
    assert sized().size_gb == 17.0, "the two halves are one model"


@pytest.mark.parametrize(("name", "bits"), [
    ("a/X-4bit", 4), ("a/X-mlx-2.5bit", 2.5), ("a/X-oQ2e", 2), ("a/X-TQ3", 3), ("a/X-MXFP4", 4), ("a/X-27B", None), ("a/X-Q8", 8)])
def test_bits_come_from_the_copys_name(name, bits):
    assert field.bits(name) == bits


def test_the_next_map_says_what_moved(world):
    run(world)
    assert world.kinds(jobs.MAP)[-1]["first"] is True
    world.now = NOW + timedelta(days=31)
    web = world.web
    web.sizes |= {"ann/Nova-2-8B-4bit": 20, "bob/Nova-2-8B-4bit": 20}
    next(o for o in web.originals if o["id"] == "maker/Qwen3.6-9B")["gated"] = "manual"  # its maker closed it
    web.add(entry_of("maker/Nova-2-5B", 5))
    run(world)
    newest = world.kinds(jobs.MAP)[-1]
    assert (newest["first"], newest["joined"], newest["left"]) == (False, ["maker/Nova-2-5B"], ["maker/Qwen3.6-9B"])
    assert newest["moved"] == [["maker/Nova-2-8B", "might", "resize"]]
    assert len(world.kinds(jobs.REPORT)) == 2


def test_one_unreadable_model_is_left_out_and_many_stop_the_run(world):
    run(world)
    world.now = NOW + timedelta(days=31)
    del world.web.sizes["ann/Nova-2-4B-4bit"]
    world.web.pages[f"{sources.HUB}/api/models/ann/Nova-2-4B-4bit/tree/main?recursive=true"] = SiteError("huggingface.co: HTTP 500")
    run(world)
    newest = world.kinds(jobs.MAP)[-1]
    assert newest["problems"] == ["huggingface.co: HTTP 500"] and newest["count"] == 2 and newest["left"] == []
    for n in range(4):
        world.web.add(entry_of(f"maker/Nova-2-9B-v{n}", 9))
        world.web.pages[f"{sources.HUB}/api/models/ann/Nova-2-9B-v{n}-4bit/tree/main?recursive=true"] = SiteError("huggingface.co: HTTP 500")
    world.now += timedelta(days=31)
    with pytest.raises(SiteError):
        run(world)
    assert len(world.kinds(jobs.MAP)) == 2


def test_a_full_map_fits_the_journal(world):
    long = "x" * 60
    world.web.originals = []
    for n in range(CONFIG.rules.most_models + 5):
        world.web.add(entry_of(f"maker/Nova-2-{long}-{n}", 4), people=[f"person{p}-{long[:20]}" for p in range(25)])
    run(world, most_read=1)
    assert world.kinds(jobs.MAP)[-1]["count"] == CONFIG.rules.most_models == len(rows(world))
    assert max(len(json.dumps(e["payload"])) for e in world.journal) < MAX_PAYLOAD_BYTES


def written_to(journal, world):
    for e in world.journal:
        if e["kind"] in (jobs.ROWS, jobs.MAP):
            journal.append(host.SCOUT, e["kind"], e["payload"])


def test_the_page_can_send_nothing_and_a_name_cannot_break_out_of_it(tmp_path, world):
    world.web.add(entry_of("maker/Nova-2-5B", 5, licence="</script><script>alert(1)</script>"))
    world.known = [jobs.Known("qwen3.5-4b-4bit", "ann/Nova-2-4B-4bit", ""), jobs.Known("ternary-bonsai-2.5-27b", "ann/Nova-2-8B-4bit", "")]
    run(world)
    with Journal(tmp_path / "j.db") as journal:
        written_to(journal, world)
        page = host.page(journal, host.newest(journal), ROOT / "config/models.yaml")
        assert page.count("<script") == 2 and "alert(1)</script>" not in page and "__" not in page.split("<script")[0]
        assert "default-src 'none'" in page and "connect-src" not in page
        data = json.loads(page.partition('id="data">')[2].partition("</script>")[0])
        assert {m["n"]: m["tried"] for m in data["models"] if m["reg"]} == {"maker/Nova-2-4B": "Tried", "maker/Nova-2-8B": ""}
        journal.append(compare.ACTOR, compare.KIND, {"model": "prism-ml/Ternary-Bonsai-2.5-27B-mlx-2bit"})
        assert host.tried(journal, ROOT / "config/models.yaml")["ternary-bonsai-2.5-27b"] == "Tried", "a score on the Mac says so first"


def test_a_map_with_a_piece_missing_is_not_shown(tmp_path):
    with Journal(tmp_path / "j.db") as journal:
        journal.append(host.SCOUT, jobs.MAP, {"run": NOW.isoformat(), "count": 5})
        with pytest.raises(scout_page.PageError):
            host.page(journal, host.newest(journal), ROOT / "config/models.yaml")
