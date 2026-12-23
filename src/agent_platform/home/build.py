"""Build the home page: links to everything the platform has to show (B195).

    python -m agent_platform.home.build page --out home.html [--report-host HOST]
    python -m agent_platform.home.build report-host --settings FILE

The links are written in home/links.yaml. Each one is looked up in the thing it points to, so a
dashboard, panel, report page or guide that has been renamed or removed stops the build. The page
is a single file with no server and no network requests.

The reporting app's address names our database, so it stays out of this public repository. On the
Mac, `report-host` reads it from Vault with the Mac's own identity and prints it, and nothing else.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import yaml

from agent_platform.compliance import ROOT
from agent_platform.identity import registry as registry_mod
from agent_platform.identity.registry import Registry
from agent_platform.reporting import check
from agent_platform.secrets import fetch

HOME = ROOT / "home"
DASHBOARDS = ROOT / "mac/monitoring/grafana/dashboards"
GRAFANA = "http://localhost:3000"
REPO = "https://github.com/sparrarwait/agent-platform"
REPORT = "ords/r/reporting/report"  # workspace and app, by their aliases


class LinkError(Exception):
    """A link in home/links.yaml points at something that isn't there."""


def links() -> dict[str, Any]:
    return yaml.safe_load((HOME / "links.yaml").read_text())


def report_pages() -> set[str]:
    """The aliases of the reporting app's pages, without its sign-in page."""
    found = (re.search(r"^ {4}alias: (\S+)$", p.read_text(), re.MULTILINE) for p in (ROOT / "apex/pages").glob("*.apx"))
    return {m[1] for m in found if m} - {"LOGIN"}


def grafana(uid: str, link: dict[str, Any]) -> str:
    path = DASHBOARDS / f"{uid}.json"
    if not path.is_file():
        raise LinkError(f"no Grafana dashboard is called {uid}")
    query = {}
    if "panel" in link:
        ids = [p["id"] for p in json.loads(path.read_text())["panels"] if p["title"] == link["panel"]]
        if len(ids) != 1:
            raise LinkError(f"{uid} needs exactly one panel called {link['panel']!r}, and has {len(ids)}")
        query["viewPanel"] = f"panel-{ids[0]}"
    if "days" in link:
        query |= {"from": f"now-{link['days']}d", "to": "now"}
    return f"{GRAFANA}/d/{uid}" + (f"?{urlencode(query)}" if query else "")


def address(link: dict[str, Any], report_host: str | None) -> str | None:
    """Where a link goes, or None for a report page when the report's address isn't known."""
    to = link["to"]
    kind, _, rest = to.partition(":")
    if kind == "https":
        return to
    if kind == "grafana":
        return grafana(rest, link)
    if kind == "local":
        return f"http://localhost:{rest}"
    if to == "learning":  # in the same folder, so only its name is needed
        mac = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())
        return quote(Path(mac["learning_page_path"]).name)
    if kind == "repo":
        target = ROOT / rest
        if not target.exists():
            raise LinkError(f"{rest} isn't in the repository")
        return f"{REPO}/{'tree' if target.is_dir() else 'blob'}/main/{rest}"
    if kind == "report":
        if rest not in report_pages():
            raise LinkError(f"the reporting app has no page {rest}")
        return f"https://{report_host}/{REPORT}/{rest.lower()}" if report_host else None
    raise LinkError(f"don't know how to link to {to!r}")


def section(title: str, note: str, shown: list[tuple[dict[str, Any], str | None]]) -> str:
    items = "\n".join(
        f'<li><a href="{escape(url)}"{" class=urgent" if link.get("urgent") else ""}>'
        f"<b>{escape(link['name'])}</b><span>{escape(link['what'])}</span></a></li>"
        for link, url in shown if url)
    if any(url is None for _, url in shown):
        note = "These links are missing, because the last install couldn't read the report's address from " \
               "Vault. Run the playbook again to bring them back."
    return (f"<section><h2>{escape(title)}</h2>" + (f'<p class="note">{escape(note)}</p>' if note else "")
            + (f"<ul>\n{items}\n</ul>" if items else "") + "</section>")


def page(report_host: str | None = None, registry: Registry | None = None, as_of: datetime | None = None) -> str:
    agents = (registry or registry_mod.load()).agents
    sections, urgent = [], ""
    for part in links()["sections"]:
        shown = [(link, address(link, report_host)) for link in part["links"]
                 if "agent" not in link or agents[link["agent"]].live]
        if shown:
            sections.append(section(part["title"], part.get("note", ""), shown))
        for link, url in shown:
            if link.get("urgent"):
                urgent = f'<a class="urgent" href="{escape(url or "")}">Something wrong? {escape(link["name"])}</a>'
    footer = "Made by the playbook at every install."
    if as_of:
        footer += f" This one describes the platform as it was on {as_of.day} {as_of:%B %Y at %H:%M}."
    parts = {"URGENT": urgent, "SECTIONS": "\n".join(sections), "FOOTER": footer}
    return re.sub("__([A-Z]+)__", lambda m: parts[m[1]], (HOME / "page.html").read_text())


def last_change() -> datetime | None:
    """When the checkout last changed. Not the time now, which would make every install look like a change."""
    out = subprocess.run(["git", "-C", str(ROOT), "log", "-1", "--format=%cd", "--date=format-local:%Y-%m-%dT%H:%M"],
                         capture_output=True, text=True, check=False).stdout.strip()
    return datetime.fromisoformat(out) if out else None


def report_host(settings: Path, runner: fetch.Runner = fetch.run_command) -> str:
    host, _password = check.login(fetch.fetch_secret(fetch.REPORTING_READER, fetch.load_settings(settings), runner))
    return host


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("page")
    make.add_argument("--out", required=True, help="write the page here, or - to print it")
    make.add_argument("--report-host", default="", help="the reporting app's address; leave out if not known")
    ask = commands.add_parser("report-host")
    ask.add_argument("--settings", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "report-host":
        try:
            print(report_host(args.settings))
        except (check.CheckError, fetch.SecretError, OSError, ValueError) as exc:
            print(f"FAIL  {exc}", file=sys.stderr)
            return 1
        return 0
    if args.report_host and not check.HOST.fullmatch(args.report_host):
        parser.error("--report-host must be a database address ending .oraclecloudapps.com")
    made = page(args.report_host or None, as_of=last_change())
    if args.out == "-":
        print(made)
    else:
        Path(args.out).write_text(made)
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
