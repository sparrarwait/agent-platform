"""The domain files point only at things that exist, and nothing has two homes.

Not every new decision or part has to be in one yet: that rule comes once open work has landed.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
FILES = sorted((ROOT / "config/domains").glob("*.yaml"))


def read(path: str):
    return yaml.safe_load((ROOT / path).read_text())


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
        named = [x for d in domains for x in d["owns"][kind]]
        assert set(named) <= known, kind
        assert len(named) == len(set(named)), kind
    for one in domains:
        assert all(p["decision"] in one["owns"]["decisions"] for p in one["principles"])
