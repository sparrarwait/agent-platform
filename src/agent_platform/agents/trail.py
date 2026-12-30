"""What an agent did on one run: each step, how long it took and what went wrong (decision B340).

The code every agent already goes through adds the steps: the gateway client, the web reader and the
model caller. At the end of a run one `<agent>.trail` event goes in the journal. Outside a run,
adding a step does nothing.

The journal is copied to Oracle, so a step holds only words from this code, a task's name, a site
the agent is allowed to read and numbers: never a prompt, an answer, a page or an error message.
The words for what went wrong also keep clear of the ones `ops` searches the logs for.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_platform.agents.appliance import Appliance

MOST_STEPS = 200  # lines kept, so the event stays well inside what platformd takes
# Nothing was done if this is all there is: a job looking whether it has already run.
LOOKING = frozenset({"read journal", "read alerts"})


@dataclass
class Trail:
    agent: str
    job: str
    run: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    began: float = field(default_factory=time.monotonic)
    steps: list[dict[str, Any]] = field(default_factory=list)
    left_out: int = 0

    def add(self, did: str, seconds: float = 0.0, wrong: str = "") -> None:
        """One step. The same step several times in a row is one line with a count."""
        last = self.steps[-1] if self.steps and not self.left_out else None
        if last and last["did"] == did and last.get("wrong", "") == wrong:
            last["times"] = last.get("times", 1) + 1
            last["seconds"] += seconds
        elif len(self.steps) < MOST_STEPS:
            self.steps.append({"did": did, "seconds": seconds, **({"wrong": wrong} if wrong else {})})
        else:
            self.left_out += 1

    def payload(self, ended: str) -> dict[str, Any]:
        return {"run": self.run, "job": self.job, "seconds": round(time.monotonic() - self.began, 1),
                "ended": ended,
                # Rounded only here: rounding as they add up made thirteen quick reads drift.
                "steps": [{**s, "seconds": round(s["seconds"], 1)} for s in self.steps],
                **({"left_out": self.left_out} if self.left_out else {})}


_current: ContextVar[Trail | None] = ContextVar("trail", default=None)


def run_id() -> str:
    """This run's number, or nothing outside one."""
    trail = _current.get()
    return trail.run if trail else ""


def add(did: str, seconds: float = 0.0, wrong: str = "") -> None:
    if trail := _current.get():
        trail.add(did, seconds, wrong)


def why(exc: BaseException) -> str:
    """What went wrong, in a fixed word or two. Never the message, which may hold what was being read."""
    status = getattr(exc, "status", 0)
    if status == 403:
        return "turned away"
    return f"http {status}" if status else "no usable answer"


@contextmanager
def step(did: str) -> Iterator[None]:
    """Time one step, and note it if it raises."""
    began = time.monotonic()
    wrong = ""
    try:
        yield
    except BaseException as exc:
        wrong = why(exc)
        raise
    finally:
        add(did, time.monotonic() - began, wrong)


@contextmanager
def recorded(appliance: Appliance, agent: str, job: str, *, patient: bool = True) -> Iterator[Trail]:
    """Follow one run and write its trail when it ends, however it ends.

    Writing it never stops a run or changes how it ends. `patient` waits for a busy journal; `ops`
    doesn't, because its next look at the alerts would wait too.
    """
    # Imported here: the gateway client adds steps, so it imports this module.
    from agent_platform.agents.appliance import ApplianceError, record_patiently

    trail = Trail(agent, job)
    token = _current.set(trail)
    ended = "stopped"
    try:
        yield trail
        ended = "done"
    finally:
        _current.reset(token)  # before writing, so that writing isn't a step of its own
        if any(s["did"] not in LOOKING or "wrong" in s for s in trail.steps):
            kind = f"{agent.replace('-', '_')}.trail"
            try:
                if patient:
                    record_patiently(appliance, kind, trail.payload(ended))
                else:
                    appliance.record(kind, trail.payload(ended), timeout=10)
            except ApplianceError:
                print(f"this run's trail was not kept: {agent} {job}", flush=True)
