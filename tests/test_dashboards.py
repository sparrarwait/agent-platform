"""Grafana dashboards as code (decision B100)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
GRAFANA = ROOT / "mac" / "monitoring" / "grafana"
DASHBOARDS = sorted((GRAFANA / "dashboards").glob("*.json"))
DATASOURCES = yaml.safe_load((GRAFANA / "provisioning" / "datasources" / "datasources.yaml").read_text())
PROVIDERS = yaml.safe_load((GRAFANA / "provisioning" / "dashboards" / "dashboards.yaml").read_text())
COMPOSE = yaml.safe_load((ROOT / "mac" / "monitoring" / "compose.yaml").read_text())
UIDS = {d["uid"]: d["type"] for d in DATASOURCES["datasources"]}


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def datasource_refs(node):
    if isinstance(node, dict):
        if "datasource" in node and isinstance(node["datasource"], dict):
            yield node["datasource"]
        for value in node.values():
            yield from datasource_refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from datasource_refs(value)


def test_the_agreed_dashboards_exist():
    titles = {load(p)["title"] for p in DASHBOARDS}
    assert titles == {"Mac host", "Appliance and spend", "Local model", "Watchman", "Weekly digest", "Strategy ideas",
                      "Jobs and resources"}


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.name)
def test_dashboard_parses_and_uses_only_provisioned_data_sources(path):
    dash = load(path)
    assert dash["uid"] == path.stem and re.fullmatch(r"[a-z0-9-]{1,40}", dash["uid"])
    assert dash["panels"], "a dashboard with no panels"
    refs = list(datasource_refs(dash))
    assert refs, "every panel names its data source"
    for ref in refs:
        assert ref.get("uid") in UIDS, f"unknown data source {ref}"
        assert ref.get("type") == UIDS[ref["uid"]], ref
    assert "__inputs" not in dash, "an exported dashboard with import placeholders"


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.name)
def test_dashboard_is_read_only_and_tidy(path):
    dash = load(path)
    assert dash["editable"] is False
    ids = [p["id"] for p in dash["panels"]]
    assert len(ids) == len(set(ids))
    for panel in dash["panels"]:
        pos = panel["gridPos"]
        assert pos["x"] + pos["w"] <= 24, f"{panel['title']} runs off the grid"
        for target in panel.get("targets", []):
            assert target.get("expr"), f"{panel['title']}: empty query"


def test_dashboard_uids_are_unique():
    uids = [load(p)["uid"] for p in DASHBOARDS]
    assert len(uids) == len(set(uids))


def test_provisioning_makes_dashboards_read_only():
    [provider] = PROVIDERS["providers"]
    assert provider["allowUiUpdates"] is False
    assert provider["disableDeletion"] is True
    assert provider["options"]["path"] == "/etc/grafana/dashboards"
    assert "./grafana/dashboards:/etc/grafana/dashboards:ro" in COMPOSE["services"]["grafana"]["volumes"]


def test_grafana_opens_on_a_provisioned_dashboard():
    home = COMPOSE["services"]["grafana"]["environment"]["GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH"]
    assert (GRAFANA / "dashboards" / Path(home).name).exists()


def test_appliance_dashboard_shows_spend_and_certificate_age():
    """Wave 4.4's test: LiteLLM spend and certificate age on screen."""
    text = (GRAFANA / "dashboards" / "appliance.json").read_text()
    assert "platform:claude_spend_usd:30d" in text
    assert "platform_certificate_newest_issued_timestamp_seconds" in text


def test_appliance_dashboard_shows_who_was_refused():
    [panel] = [p for p in load(GRAFANA / "dashboards" / "appliance.json")["panels"] if p["title"] == "Refused requests"]
    assert '{job="gateway"}' in panel["targets"][0]["expr"] and "attributes_agent" in panel["targets"][0]["expr"]


def test_appliance_dashboard_counts_the_platforms_tokens():
    """B205: local and Claude apart, and the local model's calls never in both."""
    panels = {p["title"]: p["targets"] for p in load(GRAFANA / "dashboards" / "appliance.json")["panels"]}
    assert 'where="local"' in panels["Local model tokens, 30 days"][0]["expr"]
    assert 'where="claude"' in panels["Claude tokens, 30 days"][0]["expr"]
    # Read at this moment: over a day's range, Grafana's last point can be five minutes old.
    assert all(panels[t][0]["instant"] is True for t in ("Local model tokens, 30 days", "Claude tokens, 30 days"))
    local, claude = (t["expr"] for t in panels["Tokens each day"])
    assert "litellm" not in local and "vllm" not in claude
    assert claude.count("litellm_") == claude.count('{requested_model!="local"}')
    assert "tokens_in" in panels["Tokens by agent, 30 days"][0]["expr"]
