"""The roadmap: epics in Chris's order, each holding items in Chris's order, and everything Chris may
do to it (decisions B232 and B255).

What an item is and how far it has got comes from `roadmap/items.yaml`, read at each install. When
an install passes, the installer notes the date each built item arrived (B254). The
order, and Chris's own ideas, reviews, thoughts and gates, are kept in one file on the Mac, and the
nightly backup copies it.

Every change goes through `Roadmap.change`, which knows a fixed list of changes and refuses
anything else. None of them starts a build, reaches an agent or leaves this file (B233).
"""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform.pages import explainers, feedback
from agent_platform.pages.asks import MOST_WAITING, Asks, listed

KINDS = ("new", "improve", "safe")
NOTES = ("review", "thought")
VERDICTS = ("happy", "change", "unsure")
MOST_NAME, MOST_WHAT, MOST_NOTE = 90, 400, 4000
MOST_UNDO, MOST_LOG = 100, 500
MOST_COMMENTS = 100
MOST_TRIES = 50  # explanations kept
JUDGING = False  # the Analyse button stays off until the analyst can judge an idea again (B274)
MOST_BYTES = 1_000_000  # of the whole file, and it is held in memory
ID = re.compile(r"[a-z][a-z0-9-]{0,40}")
ITEM_KEYS = {"id", "kind", "name", "what", "state", "needs", "done", "parked", "decisions", "built", "partly", "epic", "urgent"}
SECURITY = "security"  # the domain that goes first while there is a security problem (B255)
MOST_EPICS = 20
# The headings that changed their id when domains took the place of epics (B287). The others kept theirs.
WAS = {"local": "local-model", "platform": "roadmap-build"}
# What was split out of "platform". In an order Chris chose, these follow where "platform" stood.
SPLIT = {"roadmap-build": ("optimise", "monitoring")}

# What undo has to put back. The history is only ever added to.
PARTS = ("order", "own", "parked", "dropped", "opened", "asked", "notes", "epics", "own_epics", "grouped", "alarm",
         "comments", "tries")
EMPTY: dict[str, Any] = {"version": 1, "rev": 0, "order": [], "own": {}, "parked": {}, "dropped": {}, "opened": {},
                         "asked": {}, "notes": {}, "back": [], "log": [], "undo": [],
                         "epics": [], "own_epics": {}, "grouped": {}, "alarm": {}, "comments": {},
                         "tries": {}}
# Added after the first version, so a file from before them is still read.
LATER = ("epics", "own_epics", "grouped", "alarm", "comments", "tries")


class Refused(ValueError):
    """A change that isn't allowed. The message is shown to Chris."""


class Stale(Refused):
    """The page was showing an older roadmap than the one kept here."""


def catalogue(items: Any) -> list[dict[str, Any]]:
    """The repository's items, checked, so that a mistake stops an install and not the app."""
    if not isinstance(items, list) or not items:
        raise ValueError("the roadmap has no items")
    ids = [item.get("id") for item in items]
    for item in items:
        name = item.get("id")
        if not isinstance(name, str) or not ID.fullmatch(name) or name.startswith("own-") or ids.count(name) > 1:
            raise ValueError(f"{name!r}: every item needs an id of its own, in small letters")
        if set(item) - ITEM_KEYS or item.get("kind") not in (*KINDS, "gate"):
            raise ValueError(f"{name}: unknown key or kind")
        for key, most in (("name", MOST_NAME), ("what", MOST_WHAT), ("state", 40), ("done", 10), ("parked", MOST_WHAT)):
            value = item.get(key, "")
            if not isinstance(value, str) or len(value) > most or (key == "name" and not value):
                raise ValueError(f"{name}: {key} must be up to {most} characters")
        if not set(item.get("needs", [])) <= set(ids) - {name}:
            raise ValueError(f"{name}: needs something that isn't on the list")
    return items


def keep(path: Path, text: str) -> None:
    """All of the file or none of it, readable by its owner only."""
    fresh = path.with_suffix(".new")
    fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    fresh.replace(path)


def _text(value: Any, what: str, most: int, *, needed: bool = True) -> str:
    if not isinstance(value, str):
        raise Refused(f"{what} must be words")
    # No control characters except a new line: nothing here should be able to act on a terminal.
    value = "".join(c for c in value.replace("\r\n", "\n") if c == "\n" or c.isprintable()).strip()
    if needed and not value:
        raise Refused(f"{what} is empty")
    if len(value) > most:
        raise Refused(f"{what} is too long: {len(value)} characters, and {most} is the most")
    return value


def _random() -> str:
    """Letters only. ZAP tests for injected sums by looking for the answer, such as 89140, in what comes
    back, and random digits could hold it by chance."""
    return "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(12))


def _sampled() -> bool:
    """Whether this is one of the few that Claude checks once the Mac's model marks by itself (B421)."""
    return secrets.randbelow(explainers.SAMPLE) == 0


def _one_of(value: Any, allowed: tuple[str, ...], what: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise Refused(f"{what} must be one of {', '.join(allowed)}")
    return value


def headings(epics: Any, items: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The repository's epics, checked. With any epics at all, every item has to be in one."""
    ids = [e.get("id") for e in epics]
    for e in epics:
        name = e.get("id")
        if not isinstance(name, str) or not ID.fullmatch(name) or name.startswith("own-") or ids.count(name) > 1:
            raise ValueError(f"{name!r}: every domain needs an id of its own, in small letters")
        if set(e) - {"id", "name", "what"} or not 0 < len(e.get("name", "")) <= MOST_NAME:
            raise ValueError(f"{name}: a domain has a name and may say what it is")
    for item in items:
        if epics and item.get("epic") not in ids:
            raise ValueError(f"{item['id']}: needs a domain from the list")
    return list(epics)


class Roadmap:
    def __init__(self, items: list[dict[str, Any]], path: Path,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 delivered: Path | None = None, epics: Any = (), security: Path | None = None,
                 asks: Asks | None = None, learning: dict[str, Any] | None = None) -> None:
        self.delivered, self.security, self.asks = delivered, security, asks
        self.learning = learning or {"pages": {}, "ideas": []}
        self.items = {item["id"]: item for item in catalogue(items)}
        self.epics = {e["id"]: e for e in headings(epics, items)}
        self.path, self.clock, self.lock = path, clock, threading.Lock()
        self.data = self._load()
        before = copy.deepcopy(self.data)
        self._arrived()
        self._settle(self.data)
        if self.data != before or not path.exists():
            self._save(self.data)

    # --- the file ----------------------------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        """A file that can't be read stops the app. Starting empty would lose Chris's words at the next save."""
        if not self.path.exists():
            return copy.deepcopy(EMPTY)
        data = json.loads(self.path.read_text())
        if isinstance(data, dict):
            data = {**{key: copy.deepcopy(EMPTY[key]) for key in LATER}, **data}
        if not isinstance(data, dict) or set(data) != set(EMPTY) or data["version"] != 1:
            raise ValueError(f"{self.path} isn't a roadmap this version can read")
        for key, empty in EMPTY.items():
            if type(data[key]) is not type(empty):
                raise ValueError(f"{self.path}: {key} has the wrong shape")
        self._renamed(data)
        return data

    def _renamed(self, data: dict[str, Any]) -> None:
        """Carry Chris's order and choices over from epics to domains, in what undo would put back too."""
        was = {old: new for old, new in WAS.items() if old not in self.epics and new in self.epics}
        for held in (data, *(step["was"] for step in data["undo"])):
            if "epics" in held and was.keys() & set(held["epics"]):
                order = [was.get(e, e) for e in held["epics"]]
                for after, split in SPLIT.items():
                    if after in order:
                        at = order.index(after) + 1
                        order[at:at] = [e for e in split if e in self.epics and e not in order]
                held["epics"] = order
            if "grouped" in held:
                held["grouped"] = {n: was.get(e, e) for n, e in held["grouped"].items()}

    def _save(self, data: dict[str, Any]) -> None:
        def written() -> str:
            return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

        text = written()
        while len(text.encode()) > MOST_BYTES and data["undo"]:  # the oldest steps make way for new words
            data["undo"] = data["undo"][len(data["undo"]) // 2 + 1:]
            text = written()
        if len(text.encode()) > MOST_BYTES:
            raise Refused("The roadmap is full. Remove some old reviews or thoughts first.")
        keep(self.path, text)

    def _arrived(self) -> bool:
        """Mark as done whatever a passed install has delivered. Returns whether anything was new."""
        try:
            dates = json.loads(self.delivered.read_text()) if self.delivered else {}
            new = {n: d for n, d in dates.items()
                   if self.items.get(n, {}).get("built") and "done" not in self.items[n]
                   and isinstance(d, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)}
        except (OSError, ValueError, AttributeError):  # not written yet, or half written
            return False
        for name, date in new.items():
            self.items[name] = {**self.items[name], "done": date}
        return bool(new)

    def _settle(self, data: dict[str, Any]) -> None:
        """Give each item one place: in the order, parked, dropped or done."""
        for name, item in self.items.items():
            if "parked" in item and name not in {*data["order"], *data["parked"], *data["dropped"], *data["back"]}:
                data["parked"][name] = item["parked"]
        away = {*data["parked"], *data["dropped"], *(n for n, i in self.items.items() if "done" in i)}
        known = {*self.items, *data["own"]}
        data["order"] = [n for n in dict.fromkeys(data["order"]) if n in known and n not in away]
        after: dict[str, str] = {}  # a new item goes in after the one of its epic that it follows in the repository
        for name in self.items:
            if name in away:
                continue
            epic = self._epic_of(data, name)
            if name not in data["order"]:
                if epic in after:
                    at = data["order"].index(after[epic]) + 1
                else:
                    at = next((i for i, n in enumerate(data["order"]) if self._epic_of(data, n) == epic),
                              len(data["order"]))
                data["order"].insert(at, name)
            after[epic] = name

    # --- epics -------------------------------------------------------------------------------------

    def _epics(self, data: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {**self.epics, **{k: {**v, "id": k, "own": True} for k, v in data["own_epics"].items()}}

    def _epic_of(self, data: dict[str, Any], name: str) -> str:
        """The epic Chris put it in, or else the repository's. Empty if neither is one there is."""
        epics = self._epics(data)
        for epic in (data["grouped"].get(name), self.items.get(name, {}).get("epic")):
            if epic in epics:
                return epic
        return ""

    def _urgent(self, data: dict[str, Any]) -> bool:
        """Whether the repository has an open item that it calls a security problem."""
        return any(self.items.get(n, {}).get("urgent") and self._epic_of(data, n) == SECURITY for n in data["order"])

    def _waiting(self) -> list[str]:
        """What has a serious flaw and a fix to install. The Mac's flaw check leaves the names here (B259)."""
        try:
            names = json.loads(self.security.read_text())["waiting"] if self.security else []
        except (OSError, ValueError, KeyError, TypeError):  # not written yet
            return []
        return [n[:60] for n in names if isinstance(n, str)][:20] if isinstance(names, list) else []

    def _security_first(self, data: dict[str, Any]) -> bool:
        return SECURITY in self._epics(data) and bool(data["alarm"] or self._urgent(data) or self._waiting())

    def _own_epic_order(self, data: dict[str, Any]) -> list[str]:
        """Chris's order, whether or not security goes ahead of it at the moment."""
        epics = self._epics(data)
        return [e for e in dict.fromkeys([*data["epics"], *epics]) if e in epics]

    def _epic_order(self, data: dict[str, Any]) -> list[str]:
        order = self._own_epic_order(data)
        if self._security_first(data):
            order = [SECURITY, *(e for e in order if e != SECURITY)]
        if any(not self._epic_of(data, n) for n in data["order"]):
            order.append("")
        return order

    # --- looking -----------------------------------------------------------------------------------

    def item(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        own = data["own"].get(name)
        return {**own, "id": name, "own": True} if own else self.items[name]

    def view(self) -> dict[str, Any]:
        with self.lock:
            data = self.data
            if self._arrived():  # the installer writes its dates while this is running
                self._settle(data)
            epics = self._epic_order(data)
            known = {n: self.item(n, data) for n in (*self.items, *data["own"])}
            for name, item in known.items():
                if item.get("built") and "done" not in item:
                    known[name] = {**item, "state": "Built, waiting for its install"}
            held = self.asks.view() if self.asks else {"ready": False, "waiting": {}, "answers": {}}
            standing = explainers.standing(explainers.pairs(data["tries"], held["answers"]))
            return {
                "rev": data["rev"],
                "items": known,
                "order": sorted(data["order"], key=lambda n: epics.index(self._epic_of(data, n))),
                "epics": [self._epics(data).get(e, {"id": "", "name": "Not grouped yet"}) for e in epics],
                "epic_of": {n: self._epic_of(data, n) for n in known},
                "alarm": bool(data["alarm"]),
                "urgent": self._urgent(data),
                "waiting": self._waiting(),
                "parked": data["parked"],
                "dropped": data["dropped"],
                "done": sorted((n for n, i in self.items.items() if "done" in i),
                               key=lambda n: self.items[n]["done"], reverse=True),
                "opened": data["opened"],
                "asked": data["asked"],
                "notes": data["notes"],
                "analyse": {**held, "ready": held["ready"] and JUDGING},
                "feedback": {"ready": held["ready"], "pages": self.learning["pages"], "comments": data["comments"],
                             "ideas": {i["id"]: i["name"] for i in self.learning["ideas"]}},
                "explain": explainers.view(self.learning.get("explainers", []), data["tries"], held["answers"], standing["alone"]),
                "standing": standing,
                "log": data["log"][:60],
                "undo": data["undo"][-1]["said"] if data["undo"] else None,
            }

    # --- changing ----------------------------------------------------------------------------------

    def change(self, asked: Any) -> dict[str, Any]:
        """Do one change and say what it was. Nothing is kept unless all of it is allowed."""
        if not isinstance(asked, dict) or not isinstance(asked.get("do"), str) or type(asked.get("rev")) is not int:
            raise Refused("That isn't a change this page knows")
        rest = {k: v for k, v in asked.items() if k not in ("do", "rev")}
        known = self.CHANGES.get(asked["do"])
        if known is None or set(rest) != known[1]:
            raise Refused("That isn't a change this page knows")
        with self.lock:
            if asked["rev"] != self.data["rev"]:
                raise Stale("This page was out of date, so nothing was changed. Here is the latest.")
            data = copy.deepcopy(self.data)
            said = known[0](self, data, **rest)
            now = self.clock().isoformat(timespec="seconds")
            if asked["do"] not in ("undo", "analyse", "comment", "explain", "check"):  # a question that has been asked can't be taken back
                data["undo"] = [*data["undo"], {"said": said, "was": _difference(self.data, data)}][-MOST_UNDO:]
            data["log"] = [{"at": now, "said": said}, *data["log"]][:MOST_LOG]
            data["rev"] += 1
            self._save(data)
            self.data = data
        return {"said": said}

    def _name(self, data: dict[str, Any], name: Any, *where: str) -> str:
        """The item's id, if it is in one of these places."""
        if not isinstance(name, str) or not any(name in data[place] for place in where):
            raise Refused("That item isn't there any more")
        return name

    def _called(self, data: dict[str, Any], name: str) -> str:
        return f"“{self.item(name, data)['name']}”"

    def _own_id(self) -> str:
        return f"own-{_random()}"

    def _place(self, data: dict[str, Any], name: str, before: Any) -> None:
        """Above `before`, or at the end of its domain."""
        epic = self._epic_of(data, name)
        if before is not None:
            before = self._name(data, before, "order")
            if before == name:
                raise Refused("An item can't go above itself")
            if self._epic_of(data, before) != epic:
                raise Refused("That is in another domain. Change the item's domain first")
        order = [n for n in data["order"] if n != name]
        mates = [i for i, n in enumerate(order) if self._epic_of(data, n) == epic]
        order.insert(order.index(before) if before else (mates[-1] + 1 if mates else len(order)), name)
        data["order"] = order

    def _move(self, data: dict[str, Any], id: Any, before: Any) -> str:
        name = self._name(data, id, "order")
        self._place(data, name, before)
        return f"Moved {self._called(data, name)} " + (f"above {self._called(data, before)}" if before else "to the end")

    def _known_epic(self, data: dict[str, Any], epic: Any) -> str:
        if not isinstance(epic, str) or (epic and epic not in self._epics(data)):
            raise Refused("That domain isn't there any more")
        return epic

    def _add(self, data: dict[str, Any], name: Any, what: Any, kind: Any, before: Any, epic: Any) -> str:
        new = self._own_id()
        data["own"][new] = {"kind": _one_of(kind, (*KINDS, "gate"), "The kind"),
                            "name": _text(name, "The name", MOST_NAME),
                            "what": _text(what, "The description", MOST_WHAT, needed=False)}
        data["grouped"][new] = self._known_epic(data, epic)
        self._place(data, new, before)
        return f"Added {self._called(data, new)}"

    def _regroup(self, data: dict[str, Any], id: Any, epic: Any) -> str:
        name = self._name(data, id, "order")
        epic = self._known_epic(data, epic)
        if not epic:
            raise Refused("Choose a domain")
        data["grouped"][name] = epic
        self._place(data, name, None)
        return f"Moved {self._called(data, name)} into “{self._epics(data)[epic]['name']}”"

    def _move_epic(self, data: dict[str, Any], epic: Any, by: Any) -> str:
        order = self._own_epic_order(data)
        if self._security_first(data):  # it keeps its own place for when the problem is over
            if epic == SECURITY:
                raise Refused("Security stays first until the problem is over")
            order.remove(SECURITY)
        if not self._known_epic(data, epic) or type(by) is not int or by not in (-1, 1):
            raise Refused("That domain can't move like that")
        at = order.index(epic)
        if not 0 <= at + by < len(order):
            raise Refused("That domain is already at the end")
        order[at], order[at + by] = order[at + by], order[at]
        if SECURITY in self._epics(data) and SECURITY not in order:
            order.insert(self._own_epic_order(data).index(SECURITY), SECURITY)
        data["epics"] = order
        return f"Moved the domain “{self._epics(data)[epic]['name']}” {'up' if by < 0 else 'down'}"

    def _add_epic(self, data: dict[str, Any], name: Any) -> str:
        if len(data["own_epics"]) >= MOST_EPICS:
            raise Refused(f"{MOST_EPICS} domains of your own is the most")
        called = _text(name, "The name", MOST_NAME)
        data["own_epics"][self._own_id()] = {"name": called}
        return f"Added the domain “{called}”"

    def _remove_epic(self, data: dict[str, Any], epic: Any) -> str:
        name = self._name(data, epic, "own_epics")
        if any(self._epic_of(data, n) == name for n in data["order"]):
            raise Refused("Move its items to another domain first")
        return f"Removed the domain “{data['own_epics'].pop(name)['name']}”"

    def _problem(self, data: dict[str, Any], open: Any) -> str:
        if type(open) is not bool or SECURITY not in self._epics(data):
            raise Refused("That isn't a change this page knows")
        data["alarm"] = {"since": self.clock().isoformat(timespec="seconds")} if open else {}
        return "Put security first: there is a problem" if open else "The security problem is over"

    def _edit(self, data: dict[str, Any], id: Any, name: Any, what: Any) -> str:
        own = data["own"][self._name(data, id, "own")]
        own["name"] = _text(name, "The name", MOST_NAME)
        own["what"] = _text(what, "The description", MOST_WHAT, needed=False)
        return f"Changed the words of {self._called(data, id)}"

    def _gate(self, data: dict[str, Any], id: Any, open: Any) -> str:
        name = self._name(data, id, "order")
        if self.item(name, data)["kind"] != "gate" or type(open) is not bool:
            raise Refused("Only a gate can be opened or closed")
        if open:
            data["opened"][name] = self.clock().isoformat(timespec="seconds")
        else:
            data["opened"].pop(name, None)
        return f"{'Opened' if open else 'Closed'} {self._called(data, name)}"

    def _away(self, data: dict[str, Any], id: Any, why: Any, place: str, did: str) -> str:
        name = self._name(data, id, "order")
        data["order"] = [n for n in data["order"] if n != name]
        data[place][name] = _text(why, "The reason", MOST_WHAT, needed=False)
        return f"{did} {self._called(data, name)}"

    def _park(self, data: dict[str, Any], id: Any, why: Any) -> str:
        return self._away(data, id, why, "parked", "Parked")

    def _drop(self, data: dict[str, Any], id: Any, why: Any) -> str:
        return self._away(data, id, why, "dropped", "Dropped")

    def _back(self, data: dict[str, Any], id: Any) -> str:
        name = self._name(data, id, "parked", "dropped")
        data["parked"].pop(name, None)
        data["dropped"].pop(name, None)
        # Remembered, or the repository's own reason for parking it would park it again.
        data["back"] = sorted({*data["back"], name})
        data["order"] = [*data["order"], name]
        return f"Brought back {self._called(data, name)}"

    def _asked(self, data: dict[str, Any], id: Any) -> str:
        name = self._name(data, id, "order")
        data["asked"][name] = self.clock().isoformat(timespec="seconds")
        return f"Copied a request for a plan for {self._called(data, name)}"

    def _analyse(self, data: dict[str, Any], id: Any) -> str:
        """Leave a question about one of Chris's own ideas for the Mac's model (B269)."""
        name = self._name(data, id, "own")
        if name not in data["order"]:
            raise Refused("Bring the idea back first")
        held = self.asks.view() if self.asks else {"ready": False}
        if not (held["ready"] and JUDGING):
            raise Refused("Nothing on the Mac is set up to answer yet")
        if name in held["waiting"]:
            raise Refused("The Mac's model is already looking at that one")
        if len(held["waiting"]) >= MOST_WAITING:
            raise Refused(f"{MOST_WAITING} ideas are waiting already. Try again when one is answered")
        own = data["own"][name]
        others = [self.item(n, data) for n in (*self.items, *data["own"]) if n != name and n not in data["dropped"]]
        run = _random()
        self.asks.folder.mkdir(mode=0o700, exist_ok=True)
        keep(self.asks.folder / f"{run}.json", json.dumps({
            "run": run, "id": name, "at": self.clock().isoformat(timespec="seconds"),
            "idea": f"{own['name']}. {own['what']}".strip(),
            "items": listed([{**i, "parked": i["id"] in data["parked"]} for i in others])}, ensure_ascii=False))
        return f"Asked the Mac's model about {self._called(data, name)}"

    def _comment(self, data: dict[str, Any], page: Any, words: Any) -> str:
        """Keep a comment on a learning page, and leave it for the Mac's model to read (B328)."""
        if not isinstance(page, str) or page not in self.learning["pages"]:
            raise Refused("That page isn't in the learning area")
        words = _text(words, "Your comment", feedback.MOST_WORDS)
        if len(data["comments"]) >= MOST_COMMENTS:
            raise Refused("There are a lot of comments. Remove some old ones first.")
        name = f"comment-{_random()}"
        now = self.clock().isoformat(timespec="seconds")
        data["comments"][name] = {"page": page, "words": words, "at": now}
        held = self.asks.view() if self.asks else {"ready": False, "waiting": {}}
        # Kept either way. The model is asked only if it is there and not already behind.
        if held["ready"] and len(held["waiting"]) < MOST_WAITING and self.learning["ideas"]:
            run = _random()
            self.asks.folder.mkdir(mode=0o700, exist_ok=True)
            keep(self.asks.folder / f"{run}.json", json.dumps({
                "run": run, "id": name, "at": now, "idea": words, "kind": "comment", "page": self.learning["pages"][page],
                "items": [{**i, "built": True, "parked": False}
                          for i in feedback.closest(words, self.learning["ideas"])]}, ensure_ascii=False))
        return f"Commented on {self.learning['pages'][page]}"

    def _remove_comment(self, data: dict[str, Any], id: Any) -> str:
        data["comments"].pop(self._name(data, id, "comments"))
        return "Removed a comment"

    def _topic(self, topic: Any) -> dict[str, Any]:
        found = next((t for t in self.learning.get("explainers", []) if t["id"] == topic), None)
        if found is None:
            raise Refused("That topic isn't in the learning area")
        return found

    def _explain(self, data: dict[str, Any], topic: Any, words: Any) -> str:
        """Keep an explanation written from memory, and leave it for the Mac's model to mark."""
        found = self._topic(topic)
        words = _text(words, "Your explanation", explainers.MOST_WORDS)
        if len(data["tries"]) >= MOST_TRIES:
            raise Refused("There are a lot of explanations. Remove some old ones first.")
        name = f"try-{_random()}"
        now = self.clock().isoformat(timespec="seconds")
        data["tries"][name] = {"topic": found["id"], "words": words, "at": now, "yours": {}}
        # Kept either way, and the owner can mark it without a model.
        self._ask_to_mark(data, name, False)
        return f"Explained {found['name']}"

    def _ask_to_mark(self, data: dict[str, Any], name: str, must: bool) -> bool:
        """Leave an explanation to be marked. Claude checks it too, until the Mac's model can be left to it."""
        held = self.asks.view() if self.asks else {"ready": False, "waiting": {}, "answers": {}}
        if not held["ready"] or name in held["waiting"] or len(held["waiting"]) >= MOST_WAITING:
            return False
        mine = data["tries"][name]
        topic = self._topic(mine["topic"])
        found = explainers.pairs(data["tries"], held["answers"])
        run = _random()
        self.asks.folder.mkdir(mode=0o700, exist_ok=True)
        keep(self.asks.folder / f"{run}.json", json.dumps({
            "run": run, "id": name, "at": self.clock().isoformat(timespec="seconds"), "idea": mine["words"],
            "kind": explainers.KIND, "page": topic["name"],
            "claude": must or not explainers.standing(found)["alone"] or _sampled(),
            "learned": explainers.learned(topic["id"], found),
            "items": [{"id": p["id"], "name": p["name"], "what": p["says"], "built": True, "parked": False}
                      for p in topic["points"]]}, ensure_ascii=False))
        return True

    def _check(self, data: dict[str, Any], id: Any) -> str:
        """Ask for Claude's check of an explanation that hasn't had one."""
        name = self._name(data, id, "tries")
        answers = self.asks.view()["answers"] if self.asks else {}
        if any(m["claude"] for m in answers.get(name, {}).get("marks", [])):
            raise Refused("Claude has checked that one already")
        if not self._ask_to_mark(data, name, True):
            raise Refused("It can't be asked just now. Try again in a few minutes")
        return "Asked Claude to check an explanation"

    def _mark(self, data: dict[str, Any], id: Any, point: Any, mark: Any) -> str:
        """The owner's own mark for one point, which beats the model's."""
        held = data["tries"][self._name(data, id, "tries")]
        called = next((p["name"] for p in self._topic(held["topic"])["points"] if p["id"] == point), None)
        if called is None:
            raise Refused("That point isn't in this topic")
        mark = _one_of(mark, (explainers.COVERED, explainers.MISSED), "The mark")
        held["yours"] = {**held["yours"], point: mark}
        return f"Marked “{called}” as {mark}"

    def _remove_try(self, data: dict[str, Any], id: Any) -> str:
        data["tries"].pop(self._name(data, id, "tries"))
        return "Removed an explanation"

    def _note(self, data: dict[str, Any], on: Any, kind: Any, verdict: Any, text: Any) -> str:
        if on is not None and (not isinstance(on, str) or on not in {*self.items, *data["own"]}):
            raise Refused("That item isn't there any more")
        kind = _one_of(kind, NOTES, "The kind")
        if kind == "review":
            if on is None:
                raise Refused("A review is about an item")
            verdict = _one_of(verdict, VERDICTS, "The verdict")
        elif verdict is not None:
            raise Refused("Only a review has a verdict")
        data["notes"][f"note-{_random()}"] = {
            "on": on, "kind": kind, "verdict": verdict, "at": self.clock().isoformat(timespec="seconds"),
            "text": _text(text, f"The {kind}", MOST_NOTE, needed=kind == "thought")}
        return f"Wrote a {kind}" + (f" on {self._called(data, on)}" if on else "")

    def _edit_note(self, data: dict[str, Any], id: Any, text: Any) -> str:
        note = data["notes"][self._name(data, id, "notes")]
        note["text"] = _text(text, f"The {note['kind']}", MOST_NOTE, needed=note["kind"] == "thought")
        return f"Changed a {note['kind']}"

    def _remove_note(self, data: dict[str, Any], id: Any) -> str:
        return f"Removed a {data['notes'].pop(self._name(data, id, 'notes'))['kind']}"

    def _undo(self, data: dict[str, Any]) -> str:
        if not data["undo"]:
            raise Refused("There is nothing to undo")
        last = data["undo"].pop()
        _put_back(data, last["was"])
        self._settle(data)  # an install since then may have added or finished something
        return f"Undid: {last['said']}"

    # What the page may ask for: the change, and exactly the words that come with it.
    CHANGES: dict[str, tuple[Callable[..., str], set[str]]] = {
        "move": (_move, {"id", "before"}),
        "add": (_add, {"name", "what", "kind", "before", "epic"}),
        "regroup": (_regroup, {"id", "epic"}),
        "move-epic": (_move_epic, {"epic", "by"}),
        "add-epic": (_add_epic, {"name"}),
        "remove-epic": (_remove_epic, {"epic"}),
        "problem": (_problem, {"open"}),
        "edit": (_edit, {"id", "name", "what"}),
        "gate": (_gate, {"id", "open"}),
        "park": (_park, {"id", "why"}),
        "drop": (_drop, {"id", "why"}),
        "back": (_back, {"id"}),
        "asked": (_asked, {"id"}),
        "analyse": (_analyse, {"id"}),
        "comment": (_comment, {"page", "words"}),
        "remove-comment": (_remove_comment, {"id"}),
        "explain": (_explain, {"topic", "words"}),
        "mark": (_mark, {"id", "point", "mark"}),
        "check": (_check, {"id"}),
        "remove-try": (_remove_try, {"id"}),
        "note": (_note, {"on", "kind", "verdict", "text"}),
        "edit-note": (_edit_note, {"id", "text"}),
        "remove-note": (_remove_note, {"id"}),
        "undo": (_undo, set()),
    }


def _difference(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Only what has to be put back, so that a hundred steps of undo stay small."""
    was: dict[str, Any] = {}
    for part in (*PARTS, "back"):
        if old[part] == new[part]:
            continue
        if isinstance(old[part], list):
            was[part] = old[part]
        else:
            was[part] = {k: old[part].get(k) for k in {*old[part], *new[part]} if old[part].get(k) != new[part].get(k)}
    return was


def _put_back(data: dict[str, Any], was: dict[str, Any]) -> None:
    for part, old in was.items():
        if isinstance(old, list):
            data[part] = list(old)
            continue
        for key, value in old.items():
            if value is None:
                data[part].pop(key, None)
            else:
                data[part][key] = value
