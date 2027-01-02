"""Takes each question from the roadmap page to the `analyst` agent, and its answer back (B269).

launchd starts this when the page leaves a question in its folder, and every five minutes in case
that was missed. Neither container can see the other's folders: this reads the question, checks its
form, and starts the agent for one run. An answer counts only if the journal holds the agent's own
entry for that run with the same hash.

Every answer is added to one file on the Mac with the question, the roadmap as it was, and all the
model said, so that Claude can review it later and it can become a test (B234). The page gets a
short file with the latest answer for each idea.

While the kill switch is on, or the model is away, the question waits. After two hours the page is
told that nobody answered.

    python -m agent_platform.host.analyst --registry ... --journal ... --killswitch ... \\
        --agents-dir ... --asks ... --kept ... --page ... --docker-compose ...
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.agents.analyst.jobs import ANALYSIS, ANSWER, ASK, COMMENT, MOST_CHAT, NAME, NO_VERDICT
from agent_platform.appliance import killswitch
from agent_platform.evals.replay import LocalModel, ModelGone
from agent_platform.host import runs
from agent_platform.identity import registry
from agent_platform.investment.daily import start_container
from agent_platform.journal import Journal
from agent_platform.pages import chat, explainers, feedback
from agent_platform.pages.analyse import VERDICTS
from agent_platform.pages.roadmap import keep

ACTOR = f"spiffe://platform/agent/{NAME}"
TIMEOUT = 2700  # three questions with room to reason or ten short ones, and each may be asked twice
PATIENCE = timedelta(hours=2)
MOST_ASK, MOST_ANSWER = 200_000, 400_000  # bytes
MOST_EXPORT = 2_000_000
KINDS = (COMMENT, explainers.KIND, chat.KIND)  # what is asked besides the Analyse button
SHOWN = 50  # answers in the chat kept where the page can read them
EXPORT = re.compile(r"comments-[0-9-]{17}\.md")
CHAT = {"type": str, "about": str, "seen": str, "before": list}
RUN, ID = re.compile(r"[a-z]{12}"), re.compile(r"[a-z][a-z0-9-]{0,40}")
ITEM = {"id": str, "name": str, "what": str, "built": bool, "parked": bool}
FAILED = "FAILED  the analyst gave no answer"


def _has(value: Any, form: dict[str, type]) -> bool:
    return isinstance(value, dict) and set(value) == set(form) and all(type(value[k]) is t for k, t in form.items())


def read_ask(path: Path) -> dict[str, Any] | None:
    """The question, or None if the page didn't make it."""
    try:
        if path.is_symlink() or path.stat().st_size > MOST_ASK:
            return None
        ask = json.loads(path.read_text())
        kind = ask.get("kind") if isinstance(ask, dict) else None
        more = {"kind": str, "page": str} if kind in KINDS else {}
        if kind == explainers.KIND:
            more |= {"claude": bool, "learned": list}
        if kind == chat.KIND:
            more |= CHAT
        good = (_has(ask, {"run": str, "id": str, "at": str, "idea": str, "items": list, **more}) and RUN.fullmatch(ask["run"])
                and path.stem == ask["run"] and ID.fullmatch(ask["id"]) and datetime.fromisoformat(ask["at"]).tzinfo
                and (kind != explainers.KIND or explainers.good_learned(ask["learned"]))
                and (kind != chat.KIND or (ask["type"] in chat.TYPES and all(_has(b, {"you": str, "model": str}) for b in ask["before"])))
                and (ask["items"] or kind == chat.KIND) and all(_has(i, ITEM) and ID.fullmatch(i["id"]) for i in ask["items"]))
    except (OSError, ValueError, RecursionError):
        return None
    return ask if good else None


def _said(answer: dict[str, Any], ask: dict[str, Any]) -> bool:
    """Whether what came with the verdict is in the form this kind of question gets."""
    if ask.get("kind") == COMMENT:
        return all(isinstance(s, str) and len(s) <= feedback.MOST_NAME for s in answer["said"])
    if ask.get("kind") == explainers.KIND:
        return explainers.good(answer["said"], {i["id"] for i in ask["items"]}) or (
            answer["verdict"] == NO_VERDICT and not answer["said"])
    if ask.get("kind") == chat.KIND:
        return answer["said"] == []
    return True


def read_answer(path: Path, ask: dict[str, Any], journal: Journal) -> dict[str, Any] | None:
    """The agent's answer, if it is in the right form and the journal has the same one."""
    try:
        if path.is_symlink() or path.stat().st_size > MOST_ANSWER:
            return None
        raw = path.read_bytes()
        answer = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    if (not _has(answer, {"run": str, "at": str, "verdict": str, "item": str, "why": str, "said": list, "replies": list, "prompts": dict})
            or answer["run"] != ask["run"]
            or answer["verdict"] not in ((ask["kind"],) if ask.get("kind") else VERDICTS) + (NO_VERDICT,)
            or answer["item"] not in ("", *(i["id"] for i in ask["items"]))
            or len(answer["why"]) > (MOST_CHAT if ask.get("kind") == chat.KIND else feedback.MOST_CHANGE if ask.get("kind") else 300)
            or not _said(answer, ask)):
        return None
    sha = hashlib.sha256(raw).hexdigest()
    told = [e.payload for e in journal.events(kind=ANALYSIS) if e.actor == ACTOR]
    return answer if any(p.get("run") == ask["run"] and p.get("sha256") == sha for p in told) else None


@dataclass
class Desk:
    """The folders on the Mac that a question passes through."""

    asks: Path  # the page writes here
    agent: Path  # the agent's own folder, with `ask` and `answer` in it
    kept: Path  # every question and answer, for good
    page: Path  # the latest answers, for the page to show

    def waiting(self) -> list[tuple[Path, dict[str, Any]]]:
        """Oldest first. Anything the page didn't make is taken away."""
        found = []
        for path in self.asks.glob("*.json") if self.asks.is_dir() else []:
            ask = read_ask(path)
            if ask is None:
                path.unlink(missing_ok=True)
            else:
                found.append((path, ask))
        # A message in the chat goes first: someone is looking at the screen.
        return sorted(found, key=lambda x: (x[1].get("kind") != chat.KIND, x[1]["at"], x[1]["run"]))

    def file(self, ask: dict[str, Any], answer: dict[str, Any], model: str) -> None:
        ask = {k: v for k, v in ask.items() if k not in ("seen", "before")}  # what was on a screen isn't kept
        fd = os.open(self.kept, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(json.dumps({"ask": ask, "answer": answer, "model": model}, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())

    def show(self, ready: bool) -> None:
        """Tell the page the latest answer for each idea, and whether anyone is here to answer."""
        latest, said = {}, {}
        for line in self.kept.read_text().splitlines() if self.kept.exists() else []:
            try:
                held = json.loads(line)
                ask, answer = held["ask"], held["answer"]
                if ask.get("kind") == chat.KIND:
                    said[ask["id"]] = {"at": answer["at"], "why": answer["why"], "model": held["model"]}
                    continue
                called = next((i["name"] for i in ask["items"] if i["id"] == answer["item"]), "")
                latest[ask["id"]] = {"at": answer["at"], "idea": ask["idea"], "verdict": answer["verdict"],
                                     "item": answer["item"], "called": called, "why": answer["why"]}
                if ask.get("kind") == explainers.KIND:
                    latest[ask["id"]] |= {"marks": answer["said"], "model": held["model"]}
                    del latest[ask["id"]]["idea"]  # the page has the words already, and they are long
                elif ask.get("kind"):  # ids of ideas on the list, then names of ideas that are not (B328)
                    ids = {i["id"] for i in ask["items"]}
                    latest[ask["id"]]["related"] = [s for s in answer["said"] if s in ids]
                    latest[ask["id"]]["missed"] = [s for s in answer["said"] if s not in ids]
            except (ValueError, KeyError, TypeError):  # half a line, from a Mac that lost power
                continue
        text = json.dumps({"ready": ready, "answers": latest, chat.KIND: dict(list(said.items())[-SHOWN:])}, ensure_ascii=False)
        if not self.page.exists() or self.page.read_text() != text:
            keep(self.page, text)


def hand_over(waiting: Path, shared: Path) -> int:
    """Move each file the chat made for Claude to the folder Claude reads on the Mac (B436)."""
    moved = 0
    for path in sorted(waiting.glob("comments-*.md")) if waiting.is_dir() and shared.is_dir() else []:
        if not EXPORT.fullmatch(path.name) or path.is_symlink() or path.stat().st_size > MOST_EXPORT:
            path.unlink(missing_ok=True)
            continue
        text = path.read_text()
        for name in (path.name, "latest.md"):
            keep(shared / name, text)
            (shared / name).chmod(0o640)  # the platform's account and the Mac's own users, not everyone
        path.unlink()
        moved += 1
    return moved


def nobody(ask: dict[str, Any], now: datetime) -> dict[str, Any]:
    return {"run": ask["run"], "at": now.isoformat(timespec="seconds"), "verdict": NO_VERDICT, "item": "",
            "why": "The Mac's model couldn't be reached for two hours. Ask again later.", "said": [], "replies": [], "prompts": {}}


def work(desk: Desk, journal: Journal, engaged: Callable[[], bool], start: Callable[[], int], model: Callable[[], str],
         now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> tuple[int, str]:
    """Answer what is waiting, one at a time. Returns the exit code and a line for the log, with nobody's words in it."""
    answered = 0
    while asks := desk.waiting():
        path, ask = asks[0]
        given = desk.agent / "answer" / ANSWER
        given.unlink(missing_ok=True)
        answer, code = None, ""
        if not engaged():
            keep(desk.agent / "ask" / ASK, json.dumps(ask, ensure_ascii=False))
            try:
                code = f" (exit code {start()})"
            except (OSError, subprocess.TimeoutExpired) as exc:
                code = f" ({type(exc).__name__})"
            answer = read_answer(given, ask, journal)
            (desk.agent / "ask" / ASK).unlink(missing_ok=True)
            given.unlink(missing_ok=True)
        if answer is None and now() - datetime.fromisoformat(ask["at"]) < PATIENCE:
            return (1, FAILED + code) if code else (0, "the kill switch is on, so the question waits")
        desk.file(ask, answer or nobody(ask, now()), model() if answer else "")
        desk.show(True)
        path.unlink(missing_ok=True)
        answered += 1
    return 0, f"{answered} answered" if answered else ""


def _weights() -> str:
    try:
        return LocalModel(timeout=10).weights()
    except ModelGone:
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.analyst", description=__doc__.splitlines()[0])
    for name in ("registry", "journal", "killswitch", "agents-dir", "asks", "kept", "page"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--for-claude", type=Path, help="where the chat leaves a file for Claude")
    parser.add_argument("--shared", type=Path, help="the folder on the Mac that Claude reads it from")
    parser.add_argument("--docker-compose", default="docker-compose")
    args = parser.parse_args(argv)
    desk = Desk(args.asks, args.agents_dir / NAME, args.kept, args.page)
    live = registry.load(args.registry).get(NAME) is not None
    if args.for_claude and args.shared:
        hand_over(args.for_claude, args.shared)  # also while nothing can answer
    desk.show(live)
    if not live:
        return 0
    with Journal(args.journal) as journal:
        code, line = work(desk, journal, lambda: killswitch.is_engaged(args.killswitch),
                          lambda: start_container(args.docker_compose, args.agents_dir, NAME, TIMEOUT), _weights)
    if line:
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(runs.measured("analyst", main))
