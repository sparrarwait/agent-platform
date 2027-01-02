"""The roadmap is ordered by domain, which the code calls an epic, then by item, with security first while there is a problem (B255)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_pages import EPICS, ITEMS, do

from agent_platform.pages.roadmap import Refused, Roadmap

ROOT = Path(__file__).resolve().parent.parent
TWO = [{"id": "local", "name": "Local"}, {"id": "security", "name": "Security"}]
MIXED = [
    {"id": "a", "kind": "new", "name": "A", "epic": "local"},
    {"id": "s", "kind": "safe", "name": "S", "epic": "security"},
    {"id": "b", "kind": "new", "name": "B", "epic": "local"},
]


def app(tmp_path, items=MIXED) -> Roadmap:
    return Roadmap(items, tmp_path / "roadmap.json", epics=TWO)


def test_the_list_is_ordered_by_epic_then_item(tmp_path):
    r = app(tmp_path)
    assert r.view()["order"] == ["a", "b", "s"]
    do(r, "move", id="b", before="a")
    do(r, "move", id="b", before=None)  # the end of its own epic, not of the whole list
    assert r.view()["order"] == ["a", "b", "s"]
    with pytest.raises(Refused, match="another domain"):
        do(r, "move", id="a", before="s")
    do(r, "move-epic", epic="security", by=-1)
    assert r.view()["order"] == ["s", "a", "b"]
    do(r, "add-epic", name="Mine")
    mine = r.view()["epics"][-1]["id"]
    do(r, "regroup", id="a", epic=mine)
    assert r.view()["order"] == ["s", "b", "a"]
    with pytest.raises(Refused, match="Move its items"):
        do(r, "remove-epic", epic=mine)
    do(r, "regroup", id="a", epic="local")
    do(r, "remove-epic", epic=mine)
    assert [e["id"] for e in r.view()["epics"]] == ["security", "local"]
    for _ in range(2):  # undo restores the epic and where the item was
        do(r, "undo")
    assert app(tmp_path).view()["order"] == r.view()["order"] == ["s", "b", "a"]


def test_security_goes_first_while_there_is_a_problem(tmp_path):
    r = app(tmp_path)
    do(r, "problem", open=True)
    assert r.view()["order"] == ["s", "a", "b"] and r.view()["alarm"]
    do(r, "problem", open=False)
    assert r.view()["order"] == ["a", "b", "s"]
    urgent = [MIXED[0], {**MIXED[1], "urgent": True}, MIXED[2]]
    assert app(tmp_path, urgent).view()["order"] == ["s", "a", "b"]
    finished = [MIXED[0], {**MIXED[1], "urgent": True, "done": "2026-12-25"}, MIXED[2]]
    assert not app(tmp_path, finished).view()["urgent"]


def test_a_waiting_security_fix_puts_security_first_by_itself(tmp_path):
    """B259. The Mac's flaw check leaves the names in a file that the app can only read."""
    told = tmp_path / "security.json"
    r = Roadmap(MIXED, tmp_path / "roadmap.json", epics=TWO, security=told)
    do(r, "add-epic", name="Mine")
    assert [e["id"] for e in r.view()["epics"]][:2] == ["local", "security"]
    told.write_text('{"waiting": ["grafana"]}')  # while the app is running
    view = r.view()
    assert view["order"][0] == "s" and view["waiting"] == ["grafana"] and not view["alarm"]
    mine = view["epics"][-1]["id"]
    with pytest.raises(Refused, match="stays first"):
        do(r, "move-epic", epic="security", by=1)
    do(r, "move-epic", epic=mine, by=-1)
    assert [e["id"] for e in r.view()["epics"]] == ["security", mine, "local"]
    told.write_text('{"waiting": []}')  # installed: Chris's own order is back, with the move in it
    assert [e["id"] for e in r.view()["epics"]] == [mine, "security", "local"]
    for odd in ("", "[]", '{"waiting": 3}', '{"waiting": [3]}'):
        told.write_text(odd)
        assert r.view()["waiting"] == []


def test_a_roadmap_from_before_epics_keeps_everything(tmp_path):
    flat = [{k: v for k, v in i.items() if k != "epic"} for i in MIXED]
    old = Roadmap(flat, tmp_path / "roadmap.json")
    do(old, "move", id="b", before="a")
    do(old, "note", on="a", kind="review", verdict="happy", text="Yes")
    saved = json.loads((tmp_path / "roadmap.json").read_text())
    for later in ("epics", "own_epics", "grouped", "alarm"):
        del saved[later]
    saved["own"] = {"own-abc": {"kind": "new", "name": "My idea", "what": ""}}
    saved["order"].append("own-abc")
    (tmp_path / "roadmap.json").write_text(json.dumps(saved))
    view = app(tmp_path).view()
    assert view["order"] == ["b", "a", "s", "own-abc"] and view["epics"][-1]["name"] == "Not grouped yet"
    assert [n["text"] for n in view["notes"].values()] == ["Yes"]


def test_the_playbook_writes_what_the_app_and_installer_read(tmp_path):
    tasks = yaml.safe_load((ROOT / "mac/ansible/roles/pages/tasks/main.yml").read_text())
    [task] = [t for t in tasks if t["name"].startswith("Put the roadmap's items")]
    assert task["loop"] == ["items", "epics", "areas", "pages"] and "-m agent_platform.pages.grouping " in task["ansible.builtin.copy"]["content"]
    assert task["ansible.builtin.copy"]["dest"].endswith("/runtime/{{ item }}.json")
    assert Roadmap(ITEMS, tmp_path / "roadmap.json", epics=EPICS).view()["order"]


@pytest.mark.parametrize("part", ["items", "epics"])
def test_what_the_playbook_runs_prints_the_part_it_is_asked_for(part):
    out = subprocess.run([sys.executable, "-m", "agent_platform.pages.grouping", part], check=True,
                         capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    assert json.loads(out.stdout) == (ITEMS if part == "items" else EPICS)


def test_each_item_sits_in_the_domain_that_owns_it():
    """B287."""
    home = {item: f.stem for f in (ROOT / "config/domains").glob("*.yaml")
            for item in yaml.safe_load(f.read_text())["owns"]["roadmap"]}
    assert {i["id"]: i["epic"] for i in ITEMS} == {i["id"]: home[i["id"]] for i in ITEMS}
    assert len(EPICS) == 9 and all(e["name"] and e["what"] for e in EPICS)


OLD = [{"id": e, "name": e} for e in ("local", "learning", "platform", "security")]
NEW = [{"id": e, "name": e} for e in ("local-model", "learning", "roadmap-build", "optimise", "monitoring", "security")]
# Made-up items: the old epic and the new domain of each.
MOVED = {"l1": ("local", "local-model"), "l2": ("local", "local-model"), "l3": ("local", "security"),
         "c1": ("learning", "learning"), "p1": ("platform", "roadmap-build"), "p2": ("platform", "optimise"),
         "p3": ("platform", "roadmap-build"), "s1": ("security", "security")}


def test_what_chris_keeps_on_the_mac_carries_over_from_epics_to_domains(tmp_path):
    """B287. Chris's order, groups and words are only on the Mac, so this stands in for them."""
    def made(side):
        return [{"id": n, "kind": "new", "name": n, "epic": e[side]} for n, e in MOVED.items()]

    old = Roadmap(made(0), tmp_path / "roadmap.json", epics=OLD)
    do(old, "move", id="l2", before="l1")
    do(old, "move", id="p3", before="p1")
    do(old, "move-epic", epic="platform", by=-1)
    do(old, "move-epic", epic="platform", by=-1)
    do(old, "add-epic", name="Mine")
    mine = old.view()["epics"][-1]["id"]
    do(old, "regroup", id="c1", epic="local")
    do(old, "regroup", id="s1", epic="platform")
    do(old, "note", on="l1", kind="review", verdict="happy", text="Yes")
    do(old, "move-epic", epic=mine, by=-1)  # the step that undo will take back
    before, saved = old.view(), json.loads((tmp_path / "roadmap.json").read_text())
    assert [e["id"] for e in before["epics"]] == ["platform", "local", "learning", mine, "security"]

    new = Roadmap(made(1), tmp_path / "roadmap.json", epics=NEW)
    view = new.view()
    assert [e["id"] for e in view["epics"]] == ["roadmap-build", "optimise", "monitoring", "local-model",
                                               "learning", mine, "security"]
    assert view["epic_of"]["c1"] == "local-model" and view["epic_of"]["s1"] == "roadmap-build"
    for name in MOVED:  # everything is somewhere, and only the files' own moves changed which group
        assert view["epic_of"][name]
    assert view["order"] == ["p3", "p1", "s1", "p2", "l2", "l1", "c1", "l3"]
    assert view["notes"] == before["notes"]
    do(new, "undo")
    assert [e["id"] for e in new.view()["epics"]][-3:] == ["learning", "security", mine]
    kept = json.loads((tmp_path / "roadmap.json").read_text())
    assert kept["grouped"] == {"c1": "local-model", "s1": "roadmap-build"}
    assert kept["order"] == saved["order"]
