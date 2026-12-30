"""Every live decision, part, agent and roadmap item has one home among the domain files (B285)."""

import re
from pathlib import Path

import yaml

from agent_platform import domain_files

ROOT = Path(__file__).parents[1]
FILES = sorted((ROOT / "config/domains").glob("*.yaml"))


def read(path: str):
    return yaml.safe_load((ROOT / path).read_text())


def owned(one, kind: str) -> list[str]:
    """What calls this domain home. A decision no page explains is listed by name, under why not (B286)."""
    named = list(one["owns"][kind])
    if kind == "decisions":
        named += [b for items in one["owns"].get("left_out", {}).values() for b in items]
    return named


def homeless(domains, live) -> str:
    """What to edit for each thing with no home, in words. Empty when everything has one."""
    files = ", ".join(d["id"] for d in domains)
    lines = []
    for kind, things in live.items():
        held = {x for d in domains for x in owned(d, kind)}
        lines += [f"{x} has no home. Add it to `owns: {kind}:` in one file in config/domains/ ({files})."
                  for x in sorted(things - held)]
    return "\n".join(lines)


def test_the_domain_files_name_real_things_and_each_has_one_home():
    domains = [yaml.safe_load(f.read_text()) for f in FILES]
    real = {
        "parts": {p["id"] for p in read("learn/map.yaml")["parts"]},
        "agents": {a["name"] for a in read("config/agents.yaml")["agents"]},
        "roadmap": {i["id"] for i in read("roadmap/items.yaml")["items"]},
        "decisions": set(re.findall(r"^\| (B\d+) \|", (ROOT / "DECISIONS.md").read_text(), re.MULTILINE)),
    }
    assert [d["id"] for d in domains] == [f.stem for f in FILES]
    for kind, known in real.items():
        named = [x for d in domains for x in owned(d, kind)]
        assert set(named) <= known, kind
        assert len(named) == len(set(named)), f"{kind} with two homes: {sorted({x for x in named if named.count(x) > 1})}"
    replaced = set(re.findall(r"^\| (B\d+) \|.*\| Superseded", (ROOT / "DECISIONS.md").read_text(), re.MULTILINE))
    missing = homeless(domains, {**real, "decisions": real["decisions"] - replaced})
    assert not missing, missing
    for one in domains:
        assert all(p["decision"] in owned(one, "decisions") for p in one["principles"])


def test_something_new_with_no_home_is_named_with_where_to_put_it():
    domains = [{"id": "gateway", "owns": {"decisions": ["B7"]}}, {"id": "security", "owns": {"decisions": []}}]
    assert homeless(domains, {"decisions": {"B7"}}) == ""
    assert homeless(domains, {"decisions": {"B7", "B999"}}) == (
        "B999 has no home. Add it to `owns: decisions:` in one file in config/domains/ (gateway, security).")


def test_a_file_that_explains_its_domain_explains_all_of_it():
    ids = [f.stem for f in FILES]
    for f in FILES:
        one = yaml.safe_load(f.read_text())
        if "explains" not in one:
            continue
        told = [e["id"] for e in one["explains"]]
        assert set(one["owns"]["parts"] + one["owns"]["agents"]) <= set(told), f.name
        for entry in one["explains"]:
            assert set(entry) == {"id", "name", "does", "does_not", "if_it_fails", "code"}, (f.name, entry["id"])
            assert all((ROOT / path).exists() for path in entry["code"]), (f.name, entry["id"])
        assert not set(one["today"]) & set(one["history"]), f.name
        assert set(one["today"]) | set(one["history"]) == set(owned(one, "decisions")), f.name
        assert all(d["domain"] in ids and d["domain"] != one["id"] and d["for"] for d in one["depends_on"]), f.name


def test_what_a_file_calls_unbuilt_or_switched_off_agrees_with_the_records():
    record = read("docs/decisions/enforcement.yaml")
    live = {a["name"]: a["live"] for a in read("config/agents.yaml")["agents"]}
    wrong = []
    for f in FILES:
        one = domain_files.read(ROOT, f.stem)
        assert not re.search(r"\{\w+\}", str(list(one["explains"]))), f"{f.name}: a value nobody fills in"
        wrong += [f"{f.name}: {b} says it isn't built, and the record says {record[b]['state']}"
                  for b, says in one["today"].items()
                  if says.endswith("Not built yet.") and record[b]["state"] != "planned"]
        for entry in one["explains"]:
            if entry["id"] in live and ("switched off" in " ".join(entry["does"])) == live[entry["id"]]:
                wrong.append(f"{f.name}: {entry['id']} is {'on' if live[entry['id']] else 'off'} in config/agents.yaml")
    assert not wrong, "\n".join(wrong)


def test_the_local_models_name_comes_from_the_registry():
    assert "{local_model}" in (ROOT / "config/domains/local-model.yaml").read_text()
    in_use = [m["name"] for m in read("config/models.yaml")["models"] if m["runs"] == "mac" and m["status"] == "in use"]
    assert any(in_use[0] in line for line in domain_files.read(ROOT, "local-model")["explains"][0]["does"])
