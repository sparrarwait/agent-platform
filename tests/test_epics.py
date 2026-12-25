"""The roadmap is ordered by epic, then by item, with security first while there is a problem (B255)."""

from __future__ import annotations

import json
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
    with pytest.raises(Refused, match="another epic"):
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
    assert task["loop"] == ["items", "epics"] and ")[item] | to_json" in task["ansible.builtin.copy"]["content"]
    assert task["ansible.builtin.copy"]["dest"].endswith("/runtime/{{ item }}.json")
    assert Roadmap(ITEMS, tmp_path / "roadmap.json", epics=EPICS).view()["order"]
