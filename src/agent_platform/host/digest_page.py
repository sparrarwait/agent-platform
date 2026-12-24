"""Puts each finished weekly digest where its page can read it (decision B241).

launchd starts this every five minutes. It reads the `news` agent's digests from the journal and
writes the last few to one file. The page's container can read that file and can't open the
journal, and nothing comes back this way.

The words came from other people's sites. They are passed on as words, and an address is passed on
only if it is a plain web address.

    python -m agent_platform.host.digest_page --journal journal.db --out digests.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform.agents.news.jobs import DIGEST, STORIES
from agent_platform.host import runs
from agent_platform.journal import Journal

NEWS = "spiffe://platform/agent/news"
EDITIONS = 12
WORDS = ("id", "part", "title", "source", "kind", "published", "words", "subject")
PARTS = ("read", "listen", "aware", "world")


def _safe(url: Any) -> str:
    return url if isinstance(url, str) and re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::\d+)?(?:[/?#][^\s\"'<>\\]*)?", url) else ""


def _story(held: dict[str, Any]) -> dict[str, Any]:
    if held["part"] not in PARTS or not re.fullmatch(r"[a-z]+-\d{1,2}", held["id"]):
        raise ValueError("a story with an unknown part or ID")
    links = held["links"] if held["part"] == "world" else [(held["url"], held["title"])]
    return {**{k: str(held[k]) for k in WORDS if k in held}, "minutes": int(held.get("minutes", 0)),
            "links": [[_safe(url), str(name)] for url, name in links]}


def editions(journal: Journal) -> list[dict[str, Any]]:
    """The last few digests, newest first. One written before there were stories has only its text."""
    told = {e.payload.get("run"): e.payload for e in journal.events(kind=STORIES) if e.actor == NEWS}
    found = []
    for event in [e for e in journal.events(kind=DIGEST) if e.actor == NEWS][-EDITIONS:]:
        edition: dict[str, Any] = {"id": str(event.seq), "at": event.at, "text": str(event.payload.get("text", "")), "stories": []}
        run = event.payload.get("run")
        if run and run in told:
            try:
                extra = told[run]
                whole = {"week": str(extra["week"]), "prices": [str(p) for p in extra["prices"]], "notes": [str(n) for n in extra["notes"]],
                         "stories": [_story(s) for s in extra["stories"]]}
                edition |= whole
            except (KeyError, TypeError, ValueError):
                pass  # the text still says all of it
        found.append(edition)
    return found[::-1]


def put(found: list[dict[str, Any]], out: Path) -> bool:
    """All of the file or none of it. Says whether anything was new."""
    text = json.dumps({"editions": found}, ensure_ascii=False, separators=(",", ":"))
    if out.exists() and out.read_text() == text:
        return False
    fresh = out.with_suffix(".new")
    fresh.write_text(text)
    fresh.chmod(0o600)
    fresh.replace(out)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.digest_page", description=__doc__.splitlines()[0])
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    with Journal(args.journal) as journal:
        found = editions(journal)
    if put(found, args.out):
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {len(found)} digests are on the page", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("digest-page", main))
