"""The analyst's one job (decisions B233, B268 and B269).

It reads one idea and the roadmap, both handed to it as a file, and asks the Mac's own model the
questions in pages/analyse.py. Everything it asked and was told goes in one file for the Mac to
keep. The journal gets the verdict and that file's hash and none of the words, because a copy of
the journal leaves the Mac every night and Chris's ideas don't.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform import context
from agent_platform.agents import trail
from agent_platform.agents.appliance import Appliance, record_patiently
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.pages import analyse, chat as talk, explainers, feedback
from agent_platform.pages.roadmap import keep

NAME = "analyst"
ANALYSIS = "analyst.analysis"
ASK, ANSWER = "ask.json", "answer.json"
NO_VERDICT = "none"
CLAUDE = "claude-sonnet"  # checks an explanation (B421), and nothing else
COMMENT = "comment"  # the answer to a comment on the learning area (B328)
MOST_CHAT, MOST_CHAT_TOKENS = 1500, 400  # characters kept of an answer in the chat, and the room for it
MOST_REPLY = 12_000  # characters kept of one reply, which has room for all the model's reasoning


@dataclass
class Analyst:
    appliance: Appliance
    limits: context.Limits
    prompts: Path
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: Callable[[str], None] = lambda line: print(line, flush=True)
    claude_budget_usd: float = 0

    def run(self, ask: dict[str, Any], out: Path) -> None:
        with trail.recorded(self.appliance, NAME, "analyse"):
            self._run(ask, out)

    def _run(self, ask: dict[str, Any], out: Path) -> None:
        prompts = analyse.load_prompts(self.prompts / "roadmap")
        names = {system: name for name, system in prompts.items()}
        models = Models(NAME, self.appliance, self.limits, 0, self.prompts, record_as="local_call")
        said: list[Any] = []
        replies: list[dict[str, Any]] = []

        def chat(body: dict[str, Any]) -> dict[str, Any]:
            question = names[body["messages"][0]["content"]]
            answer = models.send(question, body)
            replies.append({"question": question, "thinking": body["chat_template_kwargs"]["enable_thinking"],
                            "text": _words(answer)[-MOST_REPLY:]})
            return answer

        if ask.get("kind") == COMMENT:
            got, said, prompts = self._feedback(ask, models, replies)
        elif ask.get("kind") == explainers.KIND:
            got, said, prompts = self._explainer(ask, models, replies)
        elif ask.get("kind") == talk.KIND:
            got, prompts = self._chat(ask, models, replies)
        else:
            try:
                got = analyse.settle(analyse.analyse(chat, prompts, ask["idea"], ask["items"], said), ask["items"])
            except analyse.Unusable:
                got = analyse.Analysis(NO_VERDICT, "", "The model gave no answer that could be used. Try putting the idea in other words.")
            except context.ContextBudgetError:
                got = analyse.Analysis(NO_VERDICT, "", "The roadmap and this idea are too long for the Mac's model to read together.")
        text = json.dumps({
            "run": ask["run"], "at": self.clock().isoformat(timespec="seconds"), "verdict": got.verdict, "item": got.item,
            "why": got.why, "said": said, "replies": replies,
            "prompts": {name: hashlib.sha256(system.encode()).hexdigest() for name, system in prompts.items()},
        }, ensure_ascii=False)
        keep(out, text)
        record_patiently(self.appliance, ANALYSIS, {
            "run": ask["run"], "verdict": got.verdict, "sha256": hashlib.sha256(text.encode()).hexdigest()})
        self.log(f"{ask['run']}: {got.verdict}")

    def _feedback(self, ask: dict[str, Any], models: Models,
                  replies: list[dict[str, Any]]) -> tuple[analyse.Analysis, list[str], dict[str, str]]:
        """Which listed ideas bear on a comment, what may be missing, and a drafted change (B328)."""
        system = (self.prompts / "roadmap" / f"{feedback.QUESTION}.md").read_text()

        def chat(body: dict[str, Any]) -> dict[str, Any]:
            return models.send(feedback.QUESTION, body)

        def heard(text: str) -> None:
            replies.append({"question": feedback.QUESTION, "text": text[-MOST_REPLY:]})

        try:
            related, missed, change = feedback.suggest(chat, system, ask["page"], ask["idea"], ask["items"], heard)
        except (analyse.Unusable, context.ContextBudgetError):
            return (analyse.Analysis(NO_VERDICT, "", "The model gave no answer that could be used."), [],
                    {feedback.QUESTION: system})
        return analyse.Analysis(COMMENT, "", change), [*related, *missed], {feedback.QUESTION: system}

    def _chat(self, ask: dict[str, Any], models: Models,
              replies: list[dict[str, Any]]) -> tuple[analyse.Analysis, dict[str, str]]:
        """A message from the chat on a page, answered from what was on the screen (B436). The Mac's model only."""
        system = (self.prompts / "roadmap" / f"{talk.KIND}.md").read_text()
        earlier = "".join(f"He said: {b['you']}\nYou said: {b['model']}\n" for b in ask["before"])
        user = (f"The page: {ask['page']}. {ask['about']}\n\nOn his screen:\n{ask['seen'] or '(not given)'}\n\n"
                f"Earlier:\n{earlier or '(nothing)'}\n\nHis new {ask['type']}:\n{ask['idea']}")
        body = {**analyse.body(system, user, False), "max_tokens": MOST_CHAT_TOKENS}
        try:
            reply = _words(models.send(talk.KIND, body)).rsplit("</think>", 1)[-1].strip()[:MOST_CHAT]
        except context.ContextBudgetError:
            reply = "There is too much on this page for me to read at once. Save this for Claude."
        replies.append({"question": talk.KIND, "text": reply})
        return (analyse.Analysis(talk.KIND if reply else NO_VERDICT, "", reply or "The model gave no answer."),
                {talk.KIND: system})

    def _explainer(self, ask: dict[str, Any], models: Models,
                   replies: list[dict[str, Any]]) -> tuple[analyse.Analysis, list[dict[str, str]], dict[str, str]]:
        """Which points an explanation covers: the Mac's model first, then Claude, who isn't shown its marks (B421)."""
        name = explainers.QUESTION
        system = (self.prompts / "roadmap" / f"{name}.md").read_text()
        used = {name: system}
        try:
            local = explainers.mark(lambda body: models.send(name, body), system, ask["page"], ask["idea"], ask["items"],
                                    lambda text: replies.append({"question": name, "text": text[-MOST_REPLY:]}), ask["learned"])
        except context.ContextBudgetError:
            return analyse.Analysis(NO_VERDICT, "", "The explanation is too long for the Mac's model to read."), [], used
        claude: dict[str, dict[str, str]] = {}
        comment = ""
        if ask["claude"]:
            used["check"] = (self.prompts / NAME / "check.md").read_text()
            try:
                claude, comment = self._check(ask, models.turn, replies)
            except (ModelRefused, analyse.Unusable) as exc:
                self.log(f"{ask['run']}: Claude didn't check it ({type(exc).__name__})")
                comment = "Claude couldn't check this one, so these are the Mac's model's marks."
        return analyse.Analysis(explainers.KIND, "", comment), explainers.together(local, claude), used

    def _check(self, ask: dict[str, Any], turn: int,
               replies: list[dict[str, Any]]) -> tuple[dict[str, dict[str, str]], str]:
        models = Models(NAME, self.appliance, self.limits, self.claude_budget_usd, self.prompts, turn=turn)
        now = self.clock()
        points = "\n".join(f"- {p['id']}: {p['what']}" for p in ask["items"])
        blocks = [Block(f"The points of {ask['page']}", now, points), Block("The explanation", now, ask["idea"])]
        text = models.ask(CLAUDE, "check", blocks, "Answer with the JSON object only.", now)
        replies.append({"question": "check", "text": text[-MOST_REPLY:]})
        return explainers.read_check(text, ask["idea"], ask["items"])


def _words(answer: dict[str, Any]) -> str:
    try:
        return str(answer["choices"][0]["message"]["content"] or "")
    except (KeyError, IndexError, TypeError):
        return ""
