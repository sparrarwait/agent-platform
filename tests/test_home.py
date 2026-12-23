"""The home page (B195) must link to everything there is to see, and to nothing that isn't there."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agent_platform.home import build
from agent_platform.identity import registry as registry_mod
from agent_platform.secrets import fetch

ROOT = Path(__file__).resolve().parent.parent
HOST = "example.adb.uk-london-1.oraclecloudapps.com"
REGISTRY = registry_mod.load()
LINKS = [link for part in build.links()["sections"] for link in part["links"]]
TARGETS = {link["to"] for link in LINKS}
PAGE = build.page(HOST)
ADD_IT = "add it to home/links.yaml, so the home page shows it"


def hrefs(page: str) -> list[str]:
    return re.findall(r'href="([^"]+)"', page)


def test_every_dashboard_report_page_and_guide_has_a_link():
    dashboards = {f"grafana:{json.loads(p.read_text())['uid']}" for p in build.DASHBOARDS.glob("*.json")}
    reports = {f"report:{alias}" for alias in build.report_pages()}
    guides = {f"repo:docs/{p.name}" for p in (ROOT / "docs").glob("*.md")}
    assert dashboards and reports and guides
    missing = (dashboards | reports | guides) - TARGETS
    assert not missing, f"{sorted(missing)}: {ADD_IT}"


def test_every_agent_that_is_on_has_a_link_to_its_work():
    named = {link["agent"] for link in LINKS if "agent" in link}
    assert named <= set(REGISTRY.agents)
    missing = {a.name for a in REGISTRY.agents.values() if a.live} - named
    assert not missing, f"{sorted(missing)}: {ADD_IT}"


def test_every_port_on_the_mac_has_a_link_or_a_reason():
    published = {int(str(port).split(":")[1]) for f in (ROOT / "mac").glob("*/compose.yaml")
                 for s in yaml.safe_load(f.read_text())["services"].values() for port in s.get("ports", [])}
    linked = {int(m[1]) for url in hrefs(PAGE) if (m := re.match(r"http://localhost:(\d+)", url))}
    no_page = set(build.links()["no_page"])
    assert published - linked - no_page == set(), ADD_IT
    assert linked | no_page <= published
    assert not linked & no_page


def test_every_link_is_shown_and_leads_somewhere_safe():
    urls = hrefs(PAGE)
    assert len(urls) == len(LINKS) + 1  # the incident plan is at the top as well
    learning = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())["learning_page_path"]
    for url in urls:
        assert url.startswith(("https://", "http://localhost:")) or url == Path(learning).name.replace(" ", "%20")
    assert f"https://{HOST}/ords/r/reporting/report/overview" in urls
    assert all(len(link["what"]) <= 120 for link in LINKS)


@pytest.mark.parametrize("link", [
    {"to": "grafana:gone"}, {"to": "grafana:appliance", "panel": "Gone"}, {"to": "report:GONE"},
    {"to": "repo:docs/gone.md"}, {"to": "http://example.com"},
], ids=str)
def test_a_link_to_something_that_is_gone_stops_the_build(link):
    with pytest.raises(build.LinkError):
        build.address(link, HOST)


def test_an_agent_that_is_off_is_not_shown():
    data = yaml.safe_load((ROOT / "config/agents.yaml").read_text())
    for agent in data["agents"]:
        agent["live"] = agent["live"] and agent["name"] != "news"
    page = build.page(HOST, registry_mod.parse(data))
    assert "Weekly digest" in PAGE and "Weekly digest" not in page


def test_without_the_reports_address_the_page_says_so():
    page = build.page(None)
    assert "couldn&#x27;t read the report&#x27;s address" in page
    assert "/ords/" not in page and len(hrefs(page)) == len(hrefs(PAGE)) - len(build.report_pages())


def test_the_page_needs_no_network():
    assert "<script" not in PAGE and "src=" not in PAGE and "@import" not in PAGE and "url(" not in PAGE


def test_only_the_reports_address_leaves_vault(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(fetch, "load_settings", lambda _path: None)
    made_up = "Ab1" * 5
    secret = json.dumps({"host": HOST, "password": made_up}).encode()
    monkeypatch.setattr(fetch, "fetch_secret", lambda *_args: secret)
    assert build.main(["report-host", "--settings", str(tmp_path)]) == 0
    assert capsys.readouterr() == (f"{HOST}\n", "")
    monkeypatch.setattr(fetch, "fetch_secret", lambda *_args: secret.replace(b".com", b".evil"))
    assert build.main(["report-host", "--settings", str(tmp_path)]) == 1
    out = capsys.readouterr()
    assert out.out == "" and made_up not in out.err


def test_the_mac_gets_the_page_built_from_its_own_checkout():
    ansible = ROOT / "mac/ansible"
    ask, make, put = yaml.safe_load((ansible / "roles/home/tasks/main.yml").read_text())
    assert ask["become_user"] == "{{ platform_user }}" and ask["failed_when"] is False
    argv = make["ansible.builtin.command"]["argv"]

    def printed(host: str) -> str:
        filled = [host if "home_report_host" in a else a for a in argv[1:]]
        return subprocess.run([sys.executable, *filled], capture_output=True, text=True, check=True,
                              env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"}).stdout

    assert printed(HOST) == build.page(HOST, as_of=build.last_change()) + "\n"
    assert "couldn&#x27;t read" in printed("")
    file = put["ansible.builtin.copy"]
    assert (file["owner"], file["mode"]) == ("root", "0644")
    settings = yaml.safe_load((ansible / "group_vars/all.yml").read_text())
    # The link to the learning area is by name, so the two have to stay in one folder.
    assert Path(settings["home_page_path"]).parent == Path(settings["learning_page_path"]).parent
    roles = yaml.safe_load((ansible / "site.yml").read_text())[0]["roles"]
    assert roles[-1] == "home"
