"""A frozen day for an agent to work in (decision B170).

`Replay` stands in for the appliance. The agent's own code runs unchanged and asks its usual
questions, and the answers come from a case file, as they were (or would have been) on that day.
Only the model is real. What the agent writes, sends or switches stays in here, and every call is
kept in order, so the path can be marked as well as the answer.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from agent_platform.agents.appliance import ApplianceError
from agent_platform.models.compare import check_local, served_model, tagged

_FILENAME = re.compile(r'\{filename="[^"]*/([^"/]+)"\}')
# With thinking on (B219), the reasoning is paid for out of the same answer, so it gets this much more
# room, up to what the server's window has left (local_model_max_len).
THINKING_TOKENS, WINDOW, SPARE_TOKENS = 2048, 8192, 64
THINKING_WAIT = 900
TRIES = 11  # of a question in a long run, a minute apart
_NOT_FILES = re.compile(r'filename!~"([^"]*)"')
_MATCH, _EXCLUDE = re.compile(r'\|~ "((?:[^"\\]|\\.)*)"'), re.compile(r'!~ "((?:[^"\\]|\\.)*)"')


class ModelGone(Exception):
    """The model can't be reached. That says nothing about the agent, so the run isn't scored."""


class Backend(Protocol):
    """A model under test."""

    def count_tokens(self, system: str, user: str) -> int: ...
    def chat(self, body: dict[str, Any]) -> dict[str, Any]: ...


class LocalModel:
    """The Mac's own model, asked directly on 127.0.0.1 (B55)."""

    def __init__(self, base_url: str = "http://127.0.0.1:8000", timeout: float = 290, *, think: bool = False,
                 tag: str = "") -> None:
        self.base, self.timeout = check_local(base_url), max(timeout, THINKING_WAIT) if think else timeout
        self.think, self.tag = think, tag
        # No proxy: the request must stay on this machine.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _post(self, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data, {"Content-Type": "application/json"})
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                answer = json.loads(response.read(2_000_000))
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                raise ModelGone(f"HTTP {exc.code}") from exc
            raise ApplianceError(f"{path}: HTTP {exc.code}", exc.code) from exc
        except (OSError, ValueError) as exc:
            raise ModelGone(f"{type(exc).__name__}: {exc}") from exc
        if not isinstance(answer, dict):
            raise ModelGone("the answer is not a JSON object")
        return answer

    def weights(self) -> str:
        """What is really behind the name `local`."""
        try:
            weights = served_model(f"{self.base}/v1", lambda url, _body, _wait: self._post(url.removeprefix(self.base), None))
            return tagged(weights, self.tag)
        except ValueError as exc:
            raise ModelGone(str(exc)) from exc

    def count_tokens(self, system: str, user: str) -> int:
        answer = self._post("/tokenize", {
            "model": "local", "add_generation_prompt": True, "chat_template_kwargs": {"enable_thinking": self.think},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        if not isinstance(answer.get("count"), int):
            raise ModelGone("the model server gave no token count")
        return answer["count"]

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        if not self.think:
            return self._post("/v1/chat/completions", body)
        system, user = (m["content"] for m in body["messages"])
        room = WINDOW - SPARE_TOKENS - self.count_tokens(system, user)
        answer = self._post("/v1/chat/completions", body | {
            "max_tokens": max(body["max_tokens"], min(body["max_tokens"] + THINKING_TOKENS, room)),
            "chat_template_kwargs": {"enable_thinking": True}})
        try:
            said = answer["choices"][0]["message"]
            # The opening tag is often part of the prompt, so only the closing one comes back.
            said["content"] = str(said["content"] or "").rsplit("</think>", 1)[-1].strip()
        except (KeyError, IndexError, TypeError):
            pass  # the agent's own code refuses a strange answer
        return answer


def patiently(backend: Backend, body: dict[str, Any], say: Callable[[str], None],
              wait: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """A long run has nobody watching, so a model server that restarts gets ten minutes to come back."""
    for left in range(TRIES - 1, -1, -1):
        try:
            return backend.chat(body)
        except ModelGone as exc:
            if not left:
                raise
            say(f"  the model didn't answer ({exc}); trying again in a minute")
            wait(60)
    raise AssertionError("unreachable")


@dataclass
class Replay:
    """The same methods as `Appliance`, answered from a frozen day. Any other call fails the case."""

    route: str  # the model under test, by the name the agent calls it
    backend: Backend
    now: datetime
    firing: list[dict[str, Any]] = field(default_factory=list)
    series: dict[str, list[tuple[dict[str, str], float]]] = field(default_factory=dict)  # by query, and "ALERTS"
    lines: list[tuple[datetime, str, str]] = field(default_factory=list)  # when, log file, text
    journal: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str]] = field(default_factory=list)  # what was asked, in order
    prompts: list[str] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)

    def _asked(self, what: str, detail: str = "") -> None:
        self.calls.append((what, detail))

    def alerts(self) -> list[dict[str, Any]]:
        self._asked("alerts")
        return self.firing

    def metrics(self, promql: str, at: datetime) -> list[tuple[dict[str, str], float]]:
        self._asked("metrics", promql)
        if "ALERTS{" in promql:
            return self.series.get("ALERTS", [])
        if promql not in self.series:  # a mistake in the case or a new query, never "no data"
            raise KeyError(f"the case says nothing about {promql}")
        return self.series[promql]

    def logs(self, logql: str, start: datetime, end: datetime, limit: int) -> list[tuple[datetime, str]]:
        """Enough of LogQL for the queries in evidence.py: one file or all, one match, one exclusion."""
        self._asked("logs", logql)
        file, match, exclude = (p.search(logql) for p in (_FILENAME, _MATCH, _EXCLUDE))
        wanted, unwanted = (re.compile(json.loads(f'"{m[1]}"')) if m else None for m in (match, exclude))
        left_out = _NOT_FILES.search(logql)
        found = [(at, text) for at, name, text in sorted(self.lines)
                 if start <= at <= end and (file is None or name == file[1])
                 and not (left_out and re.fullmatch(left_out[1], f"/host/log/{name}"))
                 and (wanted is None or wanted.search(text)) and not (unwanted and unwanted.search(text))]
        return found[-limit:]

    def events(self, kind: str, since: datetime, limit: int = 50) -> tuple[list[dict[str, Any]], int]:
        self._asked("events", kind)
        found = [e for e in self.journal if e["kind"] == kind and datetime.fromisoformat(e["at"]) >= since]
        return found[-limit:], max(0, len(found) - limit)

    def record(self, kind: str, payload: dict[str, Any], timeout: float = 30) -> int:
        self._asked("record", kind)
        self.journal.append({"kind": kind, "payload": json.loads(json.dumps(payload)), "at": self.now.isoformat()})
        return len(self.journal)

    def note(self, title: str, text: str) -> None:
        self._asked("note", title)

    def engage_kill_switch(self, alert: str, reason: str) -> None:
        self._asked("engage", alert)

    def _only(self, model: str) -> None:
        if model != self.route:
            raise ApplianceError(f"{model} is not being tested")

    def count_tokens(self, model: str, system: str, user: str) -> int:
        self._only(model)
        return self.backend.count_tokens(system, user)

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        self._only(body["model"])
        self._asked("chat", body["model"])
        self.prompts.append(body["messages"][-1]["content"])
        answer = self.backend.chat(body)
        try:
            self.answers.append(str(answer["choices"][0]["message"]["content"] or ""))
        except (KeyError, IndexError, TypeError):
            self.answers.append("")
        return answer

    def recorded(self, kind: str) -> list[dict[str, Any]]:
        """What the agent itself wrote in the journal during this case."""
        return [e["payload"] for e in self.journal if e["kind"] == kind and not e.get("before")]
