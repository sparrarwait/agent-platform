"""The roadmap stays in step with what is built and installed (B254)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import yaml
from test_pages import roadmap
from test_update import NOW, Mac, go  # noqa: F401 # `go` is a fixture

from agent_platform.host import update as u

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("roadmap_check", ROOT / "scripts/roadmap_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

ITEMS = yaml.safe_load((ROOT / check.ITEMS).read_text())["items"]
ITEM = {"id": "thing", "kind": "new", "name": "A thing", "decisions": ["B1"]}


def test_the_list_agrees_with_the_record():
    record = yaml.safe_load((ROOT / check.RECORD).read_text())
    problems = []
    for item in ITEMS:
        name, listed = item["id"], item.get("decisions", [])
        finished, partly = item.get("built") or "done" in item, item.get("partly")
        states = [record[d]["state"] if d in record else None for d in listed]
        if None in states:
            problems.append(f"{name}: lists a decision that isn't in the record")
        elif finished and "planned" in states:
            problems.append(f"{name}: says it is built, but a decision on it is only planned")
        elif not finished and listed and all(s in check.BUILT for s in states) and not partly:
            problems.append(f"{name}: its decisions are all built, so say `built: true` or `partly: true`")
        if finished and ("state" in item or partly):
            problems.append(f"{name}: once built or done it has no `state` or `partly`")
        if item.get("built") and "done" in item:
            problems.append(f"{name}: `built` or `done`, not both")
    assert not problems, "\n".join(problems)


def ask(body, changed=("src/x.py",), author="sparrarwait", after="built", item=ITEM):
    return check.problems(body, author, list(changed), [item], {"B1": {"state": "planned"}}, {"B1": {"state": after}})


def test_a_pull_request_names_its_item():
    assert ask("Roadmap: thing") == []
    assert ask("Words\n\nroadmap: none, a small fix\n", after="planned") == []
    for body in ("", "Roadmap:", "Roadmap: none", "Roadmap: nothing", "<!-- Roadmap: thing -->",
                 "Roadmap: thing\nRoadmap: none, x"):
        assert ask(body), body
    assert ask("", author="dependabot[bot]") == []
    assert ask("", changed=["docs/a.md", "DECISIONS.md", "roadmap/items.yaml"], after="planned") == []
    assert ask("", changed=["docs/decisions/enforcement.yaml"]), "marking something built is not only a record"


def test_what_it_builds_is_on_the_item_it_names():
    assert "B1" in ask("Roadmap: thing", item={**ITEM, "decisions": []})[0]


def test_a_passed_install_marks_what_it_delivered(go, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(u, "PAGES", tmp_path)
    items = [{**ITEM, "built": True}, {"id": "other", "kind": "new", "name": "Other"}]

    class Pages(Mac):
        def answer(self, argv, line, stdin):
            kept = tmp_path / "delivered.json"
            if argv[-1] == str(tmp_path / "items.json"):
                return 0, json.dumps(items)
            if argv[-1] == str(kept):
                if "/usr/bin/tee" in argv:
                    kept.write_text(stdin)
                    return 0, ""
                return (0, kept.read_text()) if kept.exists() else (1, "")
            return super().answer(argv, line, stdin)

    app = roadmap(tmp_path, items)
    assert app.view()["items"]["thing"]["state"] == "Built, waiting for its install"
    failed = Pages(tmp_path, breaks="gateway-test")
    assert go(failed)[0] != 0 and not (tmp_path / "delivered.json").exists()

    result, said = go(Pages(tmp_path))
    assert result == 0 and "roadmap marked as live: thing" in said
    assert json.loads((tmp_path / "delivered.json").read_text()) == {"thing": f"{NOW:%Y-%m-%d}"}
    assert "roadmap marked" not in go(Pages(tmp_path), again=True)[1]  # the first date stays

    app.delivered = tmp_path / "delivered.json"  # the running app notices without a restart
    view = app.view()
    assert view["done"] == ["thing"] and view["order"] == ["other"]
