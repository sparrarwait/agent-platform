"""Build the home page: links to everything the platform has to show (B195).

    python -m agent_platform.home.build --out home.html [--report-host HOST] [--hosted]

The links are written in home/links.yaml. Each one is looked up in the thing it points to, so a
dashboard, panel, report page or guide that has been renamed or removed stops the build. The page
is a single file that makes no network requests.

The playbook builds it twice: `--hosted` for the Mac's own web service (B240), and once as a file for
when that service is down. A page from a web service can't link to a file, so the hosted one links to
the hosted learning area, and says where the scout's map is instead of linking to it.

The reporting app's address names our database, so it stays out of this public repository. On the
Mac it comes from the git-ignored host_vars, like the watchman's address.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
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


# Pages that are files on the Mac, by the setting that says where.
FILES = {"learning": "learning_page_path", "field-map": "field_map_path", "model-map": "model_map_path"}


def address(link: dict[str, Any], report_host: str | None, hosted: bool = False) -> str | None:
    """Where a link goes, or None if there is nowhere to send it: see `section`."""
    to = link["to"]
    kind, _, rest = to.partition(":")
    if kind == "https":
        return to
    if kind == "grafana":
        return grafana(rest, link)
    if kind == "local":
        return f"http://localhost:{rest}"
    if hosted and to in FILES:
        return "/learning" if to == "learning" else None
    if to in FILES:  # in or under the same folder, so the address needs no more than this
        mac = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())
        page = Path(mac[FILES[to]])
        return quote(str(page.relative_to(Path(mac["home_page_path"]).parent)))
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
        if url else
        f'<li><p><b>{escape(link["name"])}</b><span>{escape(link["what"])} It is a file: open the Shared folder in Finder, '
        f"then AI field map.</span></p></li>"
        for link, url in shown if url or link["to"] in FILES)
    if any(url is None and link["to"] not in FILES for link, url in shown):
        note = "These links are missing, because report_host isn't set in the Mac's own settings file, " \
               "mac/ansible/host_vars/localhost.yml."
    return (f"<section><h2>{escape(title)}</h2>" + (f'<p class="note">{escape(note)}</p>' if note else "")
            + (f"<ul>\n{items}\n</ul>" if items else "") + "</section>")


def page(report_host: str | None = None, registry: Registry | None = None, as_of: datetime | None = None,
         *, hosted: bool = False) -> str:
    agents = (registry or registry_mod.load()).agents
    sections, urgent = [], ""
    for part in links()["sections"]:
        shown = [(link, address(link, report_host, hosted)) for link in part["links"]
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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="write the page here, or - to print it")
    parser.add_argument("--report-host", default="", help="the reporting app's address; leave out if not known")
    parser.add_argument("--hosted", action="store_true", help="for the Mac's own web service, not a file")
    args = parser.parse_args(argv)
    if args.report_host and not check.HOST.fullmatch(args.report_host):
        parser.error("--report-host must be a database address ending .oraclecloudapps.com")
    made = page(args.report_host or None, as_of=last_change(), hosted=args.hosted)
    if args.out == "-":
        print(made)
    else:
        Path(args.out).write_text(made)
        print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
