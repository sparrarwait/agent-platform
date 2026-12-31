"""What the scouts' pages have in common (decisions B212 and B423): one file, filled from the journal,
that can run only its own script and send nothing anywhere.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform.journal import Journal

UK = ZoneInfo("Europe/London")


class PageError(Exception):
    """The journal's pieces don't make a whole map."""


def uk_date(run: str) -> str:
    return datetime.fromisoformat(run).astimezone(UK).date().isoformat()


def rows(journal: Journal, actor: str, kind: str, name: str, run: str) -> list[dict[str, Any]]:
    """One run's rows, put back together from the pieces that each fitted one event."""
    return [row for e in journal.events(kind=kind) if e.actor == actor and e.payload.get("run") == run for row in e.payload[name]]


def fill(template: Path, data: dict[str, Any]) -> str:
    # "<" is the only way out of a script block.
    embedded = json.dumps(data, ensure_ascii=True).replace("<", "\\u003c")
    text = template.read_text()
    script = text.partition("<script>")[2].partition("</script>")[0]  # our own file, with one such tag
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    csp = f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
    return text.replace("__CSP__", csp).replace("__DATA__", embedded)


def put(text: str, path: Path) -> None:
    """All of the page or none of it. Who may read it is decided by its folder, which the playbook makes (B212)."""
    new = path.with_name(f".{path.stem}.new")
    new.write_text(text, encoding="utf-8")
    new.replace(path)
