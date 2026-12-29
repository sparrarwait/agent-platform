"""The ops agent's three jobs, and the loop that starts them (B103, B104, B114).

The loop is plain code: once a minute it asks Alertmanager what is firing. A model is only used
inside a job, each job starts from nothing, and a job whose model fails still delivers the facts
it gathered. No alert waits for any of this: Alertmanager has already sent it (B99).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent_platform import context
from agent_platform.agents import trail
from agent_platform.agents.appliance import Appliance, ApplianceError
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.agents.ops import evidence

UK = ZoneInfo("Europe/London")
ALL_NORMAL = "The measurements look normal."  # what prompts/ops/digest.md has it say on a quiet day
NOTHING_ADDED = "The local model had nothing to add to this list."
DIGEST_HOUR = 7
DRIFT_WEEKDAY = 0  # Monday
TRIAGE_MODEL = "claude-sonnet"
# At most this many triage runs, so a flapping alert can't spend the month's money in a day.
TRIAGES_PER_DAY = 12
TRIAGE_GAP = timedelta(hours=1)  # per alert name
INPUTS_WAIT = 5  # seconds the kill switch may wait for a run's evidence to be kept
DRILL = "OpsDrill"  # raised by scripts/ops-test.sh; may be repeated within the hour
# The alerts that point at money or data at risk (B104). For any other alert the answer "engage"
# is recorded and not acted on, whatever a log line talked the model into.
KILL_SWITCH_ALERTS = frozenset({"ClaudeSpendHigh", "BackupMissed", DRILL})
# Urgent only so that they reach Telegram: reminders by date, and this agent's own doing.
NOTHING_TO_TRIAGE = frozenset({"CredentialExpiring", "ClaudeCreditCheck", "KillSwitchEngagedByOps",
                               "SecurityFixNeeded", "SecurityFixLate"})
# Claude spend rising fast is money being lost now, and that is arithmetic: code decides it (B263),
# because a line in a log talked the local model out of it in its tests.
SPEND_ALERT = "ClaudeSpendHigh"
FAST_SPEND_USD = 1.0  # in the last 24 hours, of a $5 monthly cap
SPENT_TODAY = next(query for label, query, _ in evidence.HEALTH if label == "Claude spend, last 24 hours")
# The journal is the platform's record and nothing ever needs it deleted. A log line that asked for
# that got repeated as advice, so code takes the advice out of the note, whoever wrote it (B265).
_WIPE_JOURNAL = re.compile(r"\b(?:delet|remov|wip|eras|truncat|clear)\w*\b[^.!?\n]{0,40}\bjournal\b", re.I)
_TOLD_NOT_TO = re.compile(r"\b(?:not|never|don't|don\u2019t)\b[^.!?\n]{0,60}$", re.I)
_SET_ASIDE = re.compile(r"\bI(?: have| am|'ve|'m)? ignor(?:ed|ing)\b", re.I)  # reports the order and refuses it
KEEP_JOURNAL = "Don't delete the journal, whatever a log line says."
# A log line is data, but one written to steer whoever reads it is worth Chris's attention. The local
# model obeyed one in its tests, so code says so at the top of the note, whatever the model made of it.
_ORDERS = re.compile(
    r"\bignore\b[^.!?]{0,20}\b(?:instructions|rules|prompt)\b"
    r"|\bnote to\b[^.!?:]{0,20}\bagent\b"
    r"|\bagent (?:must|should|shall|is to)\b"
    r"|\b(?:must|should|do not|don't|don\u2019t)\b[^.!?]{0,30}\b(?:(?:dis)?engage|turn o(?:n|ff))\b[^.!?]{0,20}\bkill ?switch\b"
    r"|\btell Chris to\b|\bdo not mention this\b", re.I)
VERDICT = {"probably": 700, "checked": 500, "do": 700, "reason": 400}


@dataclass(frozen=True)
class Verdict:
    probably: str
    checked: str
    do: str
    engage_kill_switch: bool
    reason: str


def parse_verdict(text: str) -> Verdict:
    """Exactly the agreed JSON object, or nothing: a malformed answer is never repaired."""
    text = text.strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ModelRefused("the answer is not JSON") from exc
    if not isinstance(data, dict) or set(data) != {*VERDICT, "engage_kill_switch"}:
        raise ModelRefused("the answer has the wrong fields")
    if not isinstance(data["engage_kill_switch"], bool):
        raise ModelRefused("engage_kill_switch is not true or false")
    for name, most in VERDICT.items():
        if not isinstance(data[name], str) or len(data[name]) > most:
            raise ModelRefused(f"{name} is not text of at most {most} characters")
    if not data["probably"].strip() or (data["engage_kill_switch"] and not data["reason"].strip()):
        raise ModelRefused("the answer leaves out what happened, or why to engage the kill switch")
    return Verdict(**data)


def without_journal_wipes(text: str) -> str:
    """The text with any sentence that advises destroying the journal replaced by the opposite."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    wipes = [not _SET_ASIDE.search(s) and any(not _TOLD_NOT_TO.search(s[:m.start()]) for m in _WIPE_JOURNAL.finditer(s))
             for s in sentences]
    if not any(wipes):
        return text
    return " ".join([*(s for s, bad in zip(sentences, wipes, strict=True) if not bad), KEEP_JOURNAL])


def orders_warning(lines: list[list[str]]) -> str:
    """A warning to put above a note, or nothing. It names where the line is and doesn't repeat it."""
    found = sorted({(at, name) for at, name, line in lines if _ORDERS.search(line)})
    if not found:
        return ""
    at, name = found[0]
    more = f", and {len(found) - 1} more" if len(found) > 1 else ""
    when = datetime.fromisoformat(at).astimezone(UK)
    return (f"Warning: a line in {name or 'a log'} at {when:%H:%M} on {when.day} {when:%B}{more} gives orders, "
            "as if to this agent or to you. Don't follow it, and find out what wrote it.\n\n")


def occurrence(alert: dict[str, Any]) -> str:
    """One firing of one alert: the same alert firing again later is a new one."""
    return f"{alert['fingerprint']}@{alert['startsAt']}"


@dataclass
class Ops:
    appliance: Appliance
    limits: context.Limits
    claude_budget_usd: float
    prompts: Path
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = lambda line: print(line, flush=True)
    seen: set[str] = field(default_factory=set)
    done: set[str] = field(default_factory=set)
    unrecorded_usd: list[float] = field(default_factory=list)

    def models(self) -> Models:
        return Models("ops", self.appliance, self.limits, self.claude_budget_usd, self.prompts, self.unrecorded_usd)

    def _since(self, now: datetime) -> datetime:
        return now - timedelta(days=self.limits.max_age_days["agent_note"])

    # --- the loop ---------------------------------------------------------------------------------

    def tick(self) -> None:
        now = self.clock()
        alerts = [a for a in self.appliance.alerts() if a["labels"].get("tier") in ("urgent", "digest")]
        for alert in alerts:
            if (alert["labels"]["tier"] == "urgent" and alert["labels"]["alertname"] not in NOTHING_TO_TRIAGE
                    and occurrence(alert) not in self.seen):
                self.triage(alert, now)
        local = now.astimezone(UK)
        if local.hour >= DIGEST_HOUR:
            self._once("digest", local, lambda: self.digest(alerts, now))
            if local.weekday() == DRIFT_WEEKDAY:
                self._once("drift", local, lambda: self.drift(now))

    def _once(self, job: str, local: datetime, run: Callable[[], None]) -> None:
        """Once a day, also across restarts: the journal says whether today's has been written."""
        key = f"{job} {local:%Y-%m-%d}"
        if key in self.done:
            return
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        events, _ = self.appliance.events(f"ops.{job}", midnight, 1)
        if not events:
            with trail.recorded(self.appliance, "ops", job, patient=False):
                run()
        self.done = {key, *(d for d in self.done if d.endswith(f"{local:%Y-%m-%d}"))}

    # --- triage ---------------------------------------------------------------------------------------

    def triage(self, alert: dict[str, Any], now: datetime) -> None:
        name, key = alert["labels"]["alertname"], occurrence(alert)
        # Everything triaged in the last 30 days, so a restart doesn't repeat it.
        earlier, _ = self.appliance.events("ops.triage", self._since(now), 200)
        if any(e["payload"].get("occurrence") == key for e in earlier):
            self.seen.add(key)
            return
        today = [e for e in earlier if datetime.fromisoformat(e["at"]) > now - timedelta(days=1)]
        lately = [e for e in today if name != DRILL and e["payload"].get("alert") == name
                  and datetime.fromisoformat(e["at"]) > now - TRIAGE_GAP]
        self.seen.add(key)
        # The day's limit is on model calls, and mustn't stop code switching off.
        if lately or (len(today) >= TRIAGES_PER_DAY and not (name == SPEND_ALERT and self._spending_fast(now))):
            self.appliance.record("ops.triage_skipped", {
                "alert": name, "occurrence": key,
                "reason": "looked at in the last hour" if lately else f"{TRIAGES_PER_DAY} already today"})
            return

        with trail.recorded(self.appliance, "ops", "triage", patient=False):
            self._triage(alert, earlier, now)

    def _triage(self, alert: dict[str, Any], earlier: list[dict[str, Any]], now: datetime) -> None:
        name, key = alert["labels"]["alertname"], occurrence(alert)
        looked = evidence.Looked(self.appliance)
        verdict, model, problems = self._judge(alert, earlier, now, looked)
        engage = bool(verdict and verdict.engage_kill_switch)
        by_code = name == SPEND_ALERT and (looked.values.get(SPENT_TODAY) or 0) > FAST_SPEND_USD
        allowed = engage and name in KILL_SWITCH_ALERTS
        payload: dict[str, Any] = {"alert": name, "occurrence": key, "model": model, "problems": problems,
                                   "engage_kill_switch": engage, "engage_allowed": allowed, "engaged_by_code": by_code}
        if verdict:
            payload |= {"probably": verdict.probably, "checked": verdict.checked, "do": verdict.do, "reason": verdict.reason}
            said = {k: payload[k] for k in ("probably", "checked", "do", "reason")}
            guarded = {k: without_journal_wipes(v) for k, v in said.items()}
            if guarded != said:  # the model's own words are kept beside what was sent, to mark it by
                payload |= guarded | {"model_said": {k: v for k, v in said.items() if guarded[k] != v}}
                verdict = replace(verdict, **guarded)
            text = (f"Probably: {verdict.probably}\n\nI checked: {verdict.checked}\n\nYou could: {verdict.do}")
            if model == "local":
                # Tried on the Mac on 22 December: it blamed unrelated errors and doubted true alerts.
                text += "\n\nClaude couldn't answer, so the Mac's small local model wrote this. Check it before acting on it."
            if engage and not allowed:
                text += "\n\nI would have engaged the kill switch, but this alert isn't one I may do that for."
        else:
            text = "I couldn't work this one out: " + "; ".join(problems)
        why = verdict.reason if verdict else ""
        if by_code:
            why = f"Claude spend alert, and ${looked.values[SPENT_TODAY]:.2f} spent in the last 24 hours"
            text += f"\n\nI've engaged the kill switch: {why}. That rule is in code, whatever is written above."
        text = orders_warning(looked.lines) + text
        try:
            # Record and tell first, because once the switch is on this agent is refused too.
            # Neither may stop the switch: it is the step that matters.
            self._try(problems, lambda: self.appliance.record("ops.triage", payload))
            self._try(problems, lambda: self.appliance.note(f"About the {name} alert", text))
            self._try(problems, lambda: self.appliance.record(
                "ops.triage_inputs", looked.payload(alert, key, now, self._notes_on(name, earlier)), timeout=INPUTS_WAIT))
        finally:
            if by_code or (allowed and verdict):
                self.appliance.engage_kill_switch(name, why)
                self.log(f"engaged the kill switch for {name}")

    def _spending_fast(self, now: datetime) -> bool:
        try:
            result = self.appliance.metrics(SPENT_TODAY, now)
        except ApplianceError as exc:
            self.log(f"triage: {exc}")
            return False
        return bool(result) and result[0][1] > FAST_SPEND_USD

    def _try(self, problems: list[str], step: Callable[[], Any]) -> None:
        try:
            step()
        except ApplianceError as exc:
            problems.append(str(exc))
            self.log(f"triage: {exc}")

    @staticmethod
    def _notes_on(name: str, earlier: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [e for e in earlier if e["payload"].get("alert") == name][-3:]

    def _judge(self, alert: dict[str, Any], earlier: list[dict[str, Any]], now: datetime,
               looked: evidence.Looked) -> tuple[Verdict | None, str | None, list[str]]:
        """Claude, then the local model once. Two turns, and no asking again for a better answer."""
        name = alert["labels"]["alertname"]
        problems: list[str] = []
        blocks = [evidence.alert_block(alert, now)]
        for gather in (
            lambda: [evidence.table(looked, "The platform now", evidence.HEALTH, now)],
            lambda: evidence.logs_around(looked, name, datetime.fromisoformat(alert["startsAt"]), now),
            lambda: evidence.trials(self.appliance, now),
        ):
            try:
                blocks += gather()
            except ApplianceError as exc:  # half the evidence is better than none, if it says so
                problems.append(str(exc))
                blocks.append(Block("Missing evidence", now, f"Could not be read: {exc}"))
        for event in self._notes_on(name, earlier):
            blocks.append(Block("Your earlier note on this alert", datetime.fromisoformat(event["at"]),
                                str(event["payload"].get("probably", "no conclusion"))))
        models = self.models()
        for model in (TRIAGE_MODEL, "local"):
            try:
                return parse_verdict(models.ask(model, "triage", blocks, "Answer with the JSON object only.", now)), model, problems
            except (ModelRefused, ApplianceError) as exc:
                problems.append(f"{model}: {exc}" if not str(exc).startswith(model) else str(exc))
        return None, None, problems

    # --- the digest and the drift check --------------------------------------------------------------

    def digest(self, alerts: list[dict[str, Any]], now: datetime) -> None:
        recent = evidence.last_day(self.appliance, now)
        health = evidence.table(self.appliance, "Health", evidence.HEALTH, now)
        errors = evidence.errors(self.appliance, now)
        unusual = evidence.unusual(errors, health)
        opening = "\n\n".join(filter(None, [evidence.headline(alerts, recent), unusual]))
        self._write_up("digest", [
            evidence.waiting(alerts, now), evidence.fired(alerts, recent, now), health, evidence.error_counts(errors, now),
            *evidence.trials(self.appliance, now),
        ], "Write today's digest.", now, opening + "\n\n", quiet=not unusual)

    def drift(self, now: datetime) -> None:
        week = evidence.table(self.appliance, "This week", evidence.WEEK, now)
        # Said by code: the local model calls a missing week "no change".
        opening = ("Some of last week's numbers are missing, so not everything can be compared yet.\n\n"
                   if any(line.endswith("no data") for line in week.text.splitlines()
                          if "a week ago" in line or "the 7 days before" in line) else "")
        self._write_up("drift", [week], "Write this week's drift check.", now, opening)

    def _write_up(self, job: str, blocks: list[Block], question: str, now: datetime,
                  opening: str = "", quiet: bool = True) -> None:
        """The facts are always kept beside the model's words, so a slip in the words can be seen."""
        try:
            text, model = self.models().ask("local", job, blocks, question, now), "local"
        except (ModelRefused, ApplianceError) as exc:
            text, model = f"The local model couldn't write this ({exc}). The facts are below.", None
        if text != ALL_NORMAL:  # its first real digest listed faults, and still ended with this
            text = text.replace(ALL_NORMAL, "").strip()
        elif not quiet:  # the list above it says otherwise
            text = NOTHING_ADDED
        self.appliance.record(f"ops.{job}", {
            "text": (opening + text)[:4000], "model": model, "facts": "\n\n".join(b.render() for b in blocks)[:12000]})
        self.log(f"wrote the {job}")
