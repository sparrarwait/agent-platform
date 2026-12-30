"""The Mac's side of sending an email (decisions B345 to B347).

A draft is a file the Mac writes and the mail page can only read. The page writes your yes or no,
with the fingerprint of the exact draft you saw. This takes a yes to the mail gate, which checks
the rules again and sends.

    ... run --registry ... --journal ... --killswitch ... --agents-dir ... --outbox ... --decisions ... --kept ...
    ... draft --outbox ... --rules ... <type> <to> <subject>        the message is read from stdin
    ... account --keys ... gmail|outlook|owner                      asks for the sign-in
    ... details --private ... --form ...                            asks what the Oracle notice says about you

launchd runs `run` when the page leaves a decision, and every five minutes in case that was missed.
"""

from __future__ import annotations

import argparse
import getpass
import http.client
import ipaddress
import json
import os
import secrets
import string
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform.agents.mailgate import jobs, send
from agent_platform.agents.mailgate import rules as mail_rules
from agent_platform.appliance import killswitch
from agent_platform.host import runs
from agent_platform.identity import registry
from agent_platform.investment.daily import start_container
from agent_platform.journal import Journal
from agent_platform.pages import notice
from agent_platform.pages.roadmap import keep

TIMEOUT = 300
SHOWN = 20  # finished emails the page still lists
STATES = ("sent", "failed", "unsure", "refused", "rejected")


@dataclass
class Desk:
    """The folders on the Mac that an email passes through."""

    outbox: Path  # drafts wait here, and status.json tells the page about them
    decisions: Path  # the page writes here
    agent: Path  # the gate's own folder, with `ask` and `answer` in it
    kept: Path  # every email that was decided on, for good
    private: Path | None = None  # your details and the blank form, which a yes to the notice also covers

    def status(self, rules: mail_rules.Rules, ready: bool) -> None:
        """Tell the page each type's name and account, what has happened, and whether sending is on."""
        done = []
        for line in self.kept.read_text().splitlines() if self.kept.exists() else []:
            try:
                held = json.loads(line)
                done.append({k: held[k] for k in ("id", "type", "to", "subject", "state", "note", "when")})
            except (ValueError, KeyError, TypeError):  # half a line, from a Mac that lost power
                continue
        types = {key: {"name": kind.name, "from": rules.accounts[kind.account]["name"]} for key, kind in rules.types.items()}
        text = json.dumps({"ready": ready, "types": types, "done": done[-SHOWN:][::-1]}, ensure_ascii=False)
        path = self.outbox / "status.json"
        if not path.exists() or path.read_text() != text:
            keep(path, text)

    def file(self, draft: dict[str, Any], state: str, note: str, when: datetime) -> None:
        """Keep the whole email and what became of it, and take it off the waiting list."""
        fd = os.open(self.kept, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "w") as out:
            line = {**draft, "state": state, "note": note, "when": when.isoformat(timespec="seconds")}
            out.write(json.dumps(line, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())
        (self.outbox / "drafts" / f"{draft['id']}.json").unlink(missing_ok=True)


def read_decision(path: Path) -> dict[str, str] | None:
    """The yes or no, or None if the page didn't make it."""
    try:
        if path.is_symlink() or path.stat().st_size > 1_000:
            return None
        found = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return None
    good = (isinstance(found, dict) and set(found) == {"id", "sha256", "say"} and all(isinstance(v, str) for v in found.values())
            and mail_rules.ID.fullmatch(found["id"]) and path.stem == found["id"] and found["say"] in ("send", "reject"))
    return found if good else None


def _tried(journal: Journal, sha: str) -> str | None:
    """What the journal says became of this exact draft: sent, unsure, or None if it was never tried."""
    of = {kind: any(e.actor == jobs.ACTOR and e.payload.get("sha256") == sha for e in journal.events(kind=kind))
          for kind in (jobs.SENDING, jobs.SENT)}
    return "sent" if of[jobs.SENT] else "unsure" if of[jobs.SENDING] else None


def _answer(path: Path, sha: str) -> tuple[str, str] | None:
    try:
        if path.is_symlink() or path.stat().st_size > 10_000:
            return None
        found = json.loads(path.read_text())
        state, note = found["state"], str(found["note"])[:300]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return (state, note) if found.get("sha") == sha and state in STATES else None


def work(desk: Desk, rules: mail_rules.Rules, journal: Journal, engaged: Callable[[], bool], start: Callable[[], int],
         now: Callable[[], datetime] = lambda: datetime.now(UTC), ready: bool = True) -> tuple[int, str]:
    """Act on each decision. Returns the exit code and a line for the log, with none of the email in it."""
    counts: dict[str, int] = {}
    waiting = False
    for path in sorted(desk.decisions.glob("*.json")) if desk.decisions.is_dir() else []:
        decision = read_decision(path)
        held = desk.outbox / "drafts" / path.name
        if decision is None or not held.is_file():
            path.unlink(missing_ok=True)
            continue
        raw = held.read_bytes()
        sha = notice.fingerprint(raw, desk.private)
        if decision["sha256"] != sha:  # not the draft that was on the screen
            path.unlink()
            continue
        try:
            draft = json.loads(raw)
            if draft["id"] != path.stem:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            path.unlink()
            held.unlink()
            continue
        if decision["say"] == "reject":
            state, note = "rejected", ""
        elif (before := _tried(journal, sha)) is None:
            if engaged():
                waiting = True
                continue
            given = desk.agent / "answer" / jobs.ANSWER
            given.unlink(missing_ok=True)
            keep(desk.agent / "ask" / jobs.ASK, json.dumps({"draft": raw.decode(), "sha256": sha}, ensure_ascii=False))
            try:
                code = f"exit code {start()}"
            except (OSError, subprocess.TimeoutExpired) as exc:
                code = type(exc).__name__
            answer = _answer(given, sha)
            (desk.agent / "ask" / jobs.ASK).unlink(missing_ok=True)
            given.unlink(missing_ok=True)
            tried = _tried(journal, sha)
            if answer and (answer[0] != "sent" or tried == "sent"):
                state, note = answer
            elif tried:
                state, note = tried, "" if tried == "sent" else "The run stopped. It may have gone: check the account."
            else:  # nothing was tried, so the draft stays and can be approved again
                path.unlink()
                return 1, f"FAILED  the mail gate didn't run ({code}). Nothing was sent"
        else:  # a run that died after sending, found on the next look
            state, note = before, "" if before == "sent" else "The run stopped. It may have gone: check the account."
        desk.file(draft, state, note, now())
        path.unlink(missing_ok=True)
        counts[state] = counts.get(state, 0) + 1
    desk.status(rules, ready)
    said = [f"{n} {state}" for state, n in sorted(counts.items())]
    if waiting:
        said.append("approved email waits, because the kill switch is on or sending is switched off")
    return 0, ", ".join(said)


def draft(outbox: Path, rules: mail_rules.Rules, kind: str, to: str, subject: str, body: str,
          now: Callable[[], datetime] = lambda: datetime.now(UTC), start: str = "") -> str:
    """Put a draft on the mail page. It is checked here too, so a mistake shows at once."""
    name = "".join(secrets.choice(string.ascii_lowercase) for _ in range(12))
    held = {"id": name, "type": kind, "to": to, "subject": subject, "body": body,
            "at": now().isoformat(timespec="seconds")}
    if (found := rules.types.get(kind)) and found.form:  # its words and dates come from the notice itself
        try:
            day = notice.check_start(start, now().date()) if start else notice.earliest_start(now().date())
        except ValueError as exc:
            raise mail_rules.Refused(str(exc)) from None
        held["subject"], held["body"] = notice.words(day.isoformat())
        held["start"] = day.isoformat()
    text = json.dumps(held, ensure_ascii=False)
    mail_rules.check(rules, text.encode())
    (outbox / "drafts").mkdir(mode=0o700, exist_ok=True)
    keep(outbox / "drafts" / f"{name}.json", text)
    return name


def _post(path: str, form: dict[str, str]) -> dict[str, Any]:
    """A form to Microsoft's sign-in, and no other host. This runs on the Mac itself, not through the gateway."""
    # A fixed host. Python checks its certificate and name by default.
    connection = http.client.HTTPSConnection(  # nosemgrep: python.lang.security.audit.httpsconnection-detected.httpsconnection-detected
        send.LOGIN, timeout=30)
    try:
        connection.request("POST", path, urllib.parse.urlencode(form), {"Content-Type": "application/x-www-form-urlencoded"})
        return json.loads(connection.getresponse().read(100_000))
    finally:
        connection.close()


def microsoft_sign_in(client_id: str, post: Callable[[str, dict[str, str]], dict[str, Any]] = _post,
                      wait: Callable[[float], None] = time.sleep, say: Callable[[str], None] = print) -> str:
    """Microsoft's sign-in by code: you sign in in a browser, and this gets permission to send only."""
    started = post("/consumers/oauth2/v2.0/devicecode", {"client_id": client_id, "scope": send.SCOPE})
    if "device_code" not in started:
        raise SystemExit(f"Nothing was changed: Microsoft said {started.get('error', 'no')}.")
    say(started["message"])
    for _ in range(int(started.get("expires_in", 900)) // max(int(started.get("interval", 5)), 1)):
        wait(int(started.get("interval", 5)))
        got = post(send.TOKEN_PATH, {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code", "client_id": client_id,
            "device_code": started["device_code"]})
        if "refresh_token" in got:
            return got["refresh_token"]
        if got.get("error") not in ("authorization_pending", "slow_down"):
            raise SystemExit(f"Nothing was changed: Microsoft said {got.get('error', 'no')}.")
    raise SystemExit("Nothing was changed: the code ran out before you signed in.")


def details(folder: Path, form: Path, ask: Callable[[str], str] = input) -> None:
    """Ask for what the Oracle notice says about you, and keep it beside Oracle's blank form. Enter keeps a value."""
    form = form.resolve()
    if not form.name.startswith("oracle-form."):  # only the copy scripts/mail-account.sh makes
        raise SystemExit("Nothing was changed: run this through scripts/mail-account.sh details.")
    blank = form.read_bytes()
    if not blank.startswith(b"%PDF") or len(blank) > notice.MOST_FORM:
        raise SystemExit("Nothing was changed: that isn't Oracle's form (a PDF).")
    try:
        before = notice.read_details(folder)
    except (OSError, ValueError):
        before = {}
    you = {}
    for key, question in notice.PRIVATE.items():
        was = before.get(key, "")
        value = ask(f"{question}{f' [{was}]' if was else ''}: ").strip() or was
        if not value and key in notice.OPTIONAL:
            you[key] = ""
            continue
        if not value or len(value) > 100 or not value.isprintable():
            raise SystemExit(f"Nothing was changed: {question.lower()} is needed.")
        if key.endswith("_ip"):
            try:
                address = ipaddress.ip_address(value)
            except ValueError:
                raise SystemExit(f"Nothing was changed: {value} isn't an internet address.") from None
            if key == "home_ip" and not address.is_global:
                raise SystemExit("Nothing was changed: that address is only inside your home. Look up your public one.")
        you[key] = value
    for name, data in ((notice.DETAILS, json.dumps(you).encode()), (notice.BLANK, blank)):
        path = folder / name
        path.unlink(missing_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(data)
    print("PASS  kept your details and Oracle's form on this Mac.")


# The lines of the details file (scripts/email-setup.sh). Nothing secret goes in it.
TEST_ADDRESS, HOTMAIL, GMAIL_LINE = "Test email address", "Hotmail address", "Gmail address"
ADDRESS_LINES = {"owner": TEST_ADDRESS, "outlook": HOTMAIL, "gmail": GMAIL_LINE}
DETAIL_LINES = {key: label.removesuffix(" (Enter for none)") for key, label in notice.PRIVATE.items()} | {"email": HOTMAIL}
HOME_IP_URL = "https://checkip.amazonaws.com"


def public_address() -> str:
    """This home's internet address, as an outside service sees it. Empty if it can't be found."""
    try:
        with urllib.request.urlopen(HOME_IP_URL, timeout=15) as answer:  # a fixed https address
            return answer.read(100).decode().strip()
    except (OSError, ValueError):
        return ""


def read_answers(text: str) -> dict[str, str]:
    """`Label: value` lines. Lines starting with # are notes."""
    found = {}
    for line in text.splitlines():
        label, colon, value = line.partition(":")
        if colon and not line.lstrip().startswith("#"):
            found[label.strip()] = value.strip()
    return found


def complete(answers: dict[str, str], full_name: str, home_ip: Callable[[], str]) -> dict[str, str]:
    """The file with what the Mac can look up added. Stops, naming every line still wrong, before anything is kept."""
    answers = dict(answers)
    names = full_name.split()
    for key, place in (("first_name", 0), ("last_name", -1)):
        if not answers.get(DETAIL_LINES[key]) and len(names) > 1:
            answers[DETAIL_LINES[key]] = names[place]
    if not answers.get(DETAIL_LINES["home_ip"]):
        answers[DETAIL_LINES["home_ip"]] = home_ip()
    wrong = [f"{DETAIL_LINES[key]} is empty" for key in notice.PRIVATE
             if key not in notice.OPTIONAL and not answers.get(DETAIL_LINES[key])]
    wrong += [f"{line} is empty" for line in (TEST_ADDRESS,) if not answers.get(line)]
    wrong += [f"{line} isn't an email address" for line in ADDRESS_LINES.values()
              if answers.get(line) and not mail_rules.ADDRESS.fullmatch(answers[line])]
    if wrong:
        raise SystemExit("Nothing was changed. In the details file:\n  " + "\n  ".join(wrong))
    return answers


def setup(keys: Path, private: Path, form: Path, answers: dict[str, str], again: bool = False,
          ask: Callable[[str], str] = input, hidden: Callable[[str], str] = getpass.getpass,
          sign_in: Callable[[str], str] = microsoft_sign_in) -> None:
    """Everything the mail gate needs. Asks only for what isn't kept in a file: IDs, a password, a sign-in."""
    questions = {notice.PRIVATE[key]: answers.get(line, "") for key, line in DETAIL_LINES.items()}
    details(private, form, ask=lambda prompt: next(v for q, v in questions.items() if prompt.startswith(q)))
    for which, line in ADDRESS_LINES.items():
        if (keys / f"{which}.json").exists() and not again:
            print(f"PASS  {which} was already set up.")
        elif not answers.get(line):
            print(f"      {which} skipped: the details file has no {line}.")
        else:
            account(keys, which, ask=ask, hidden=hidden, sign_in=sign_in, address=answers[line])


def account(keys: Path, which: str, ask: Callable[[str], str] = input, hidden: Callable[[str], str] = getpass.getpass,
            sign_in: Callable[[str], str] = microsoft_sign_in, address: str = "") -> None:
    """Ask for one account's details and keep them where only the platform account and the gate can read."""
    address = address or ask({"gmail": "Your Gmail address: ", "outlook": "Your Hotmail address: ",
                              "owner": "Your own address, for test emails: "}[which]).strip()
    if not mail_rules.ADDRESS.fullmatch(address):
        raise SystemExit("Nothing was changed: that isn't an email address.")
    data = {"address": address}
    if which == "gmail":
        password = "".join(hidden("Gmail app password, 16 letters, from Bitwarden (nothing shows as you type): ").split())
        if not (len(password) == 16 and password.isalpha()):
            raise SystemExit("Nothing was changed: an app password is 16 letters.")
        data["app_password"] = password
    if which == "outlook":
        client = ask("Application (client) ID of \"Platform mail\" (portal.azure.com, Microsoft Entra ID, App registrations): ").strip()
        if len(client) != 36 or set(client.lower()) - set("0123456789abcdef-"):
            raise SystemExit("Nothing was changed: that isn't an application ID.")
        data.update(client_id=client, refresh_token=sign_in(client))
    path = keys / f"{which}.json"
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump(data, out)
    print(f"PASS  kept the {which} details on this Mac.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.mailgate", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    for name in ("registry", "rules", "journal", "killswitch", "agents-dir", "outbox", "decisions", "kept"):
        run.add_argument(f"--{name}", type=Path, required=True)
    run.add_argument("--docker-compose", default="docker-compose")
    run.add_argument("--private", type=Path, required=True)
    write = commands.add_parser("draft")
    write.add_argument("--outbox", type=Path, required=True)
    write.add_argument("--rules", type=Path, required=True)
    write.add_argument("type")
    write.add_argument("to")
    write.add_argument("subject", nargs="?", default="", help="for a form's email, the start date if not the earliest")
    signin = commands.add_parser("account")
    signin.add_argument("--keys", type=Path, required=True)
    signin.add_argument("which", choices=("gmail", "outlook", "owner"))
    about = commands.add_parser("details")
    about.add_argument("--private", type=Path, required=True)
    about.add_argument("--form", type=Path, required=True)
    whole = commands.add_parser("setup", help="everything at once; the details file comes on standard input")
    for name in ("keys", "private", "form"):
        whole.add_argument(f"--{name}", type=Path, required=True)
    whole.add_argument("--full-name", default="")
    whole.add_argument("--again", action="store_true", help="ask again for what is already set up")
    args = parser.parse_args(argv)
    if args.command == "setup":
        answers = complete(read_answers(sys.stdin.read()), args.full_name, public_address)
        sys.stdin = Path("/dev/tty").open()  # noqa: SIM115 - the questions are asked at the keyboard
        setup(args.keys, args.private, args.form, answers, again=args.again)
        return 0
    if args.command == "account":
        account(args.keys, args.which)
        return 0
    if args.command == "details":
        details(args.private, args.form)
        return 0
    rules = mail_rules.load(args.rules)
    if args.command == "draft":
        kind = rules.types.get(args.type)
        try:
            if kind and kind.form:
                draft(args.outbox, rules, args.type, args.to, "", "", start=args.subject)
            elif not args.subject:
                raise mail_rules.Refused("this type of email needs a subject")
            else:
                draft(args.outbox, rules, args.type, args.to, args.subject, sys.stdin.read())
        except mail_rules.Refused as exc:
            print(f"FAIL  {exc}")
            return 1
        print("PASS  the draft is on the mail page: http://localhost:8303")
        return 0
    desk = Desk(args.outbox, args.decisions, args.agents_dir / jobs.NAME, args.kept, args.private)
    live = registry.load(args.registry).get(jobs.NAME) is not None
    with Journal(args.journal) as journal:
        # Switched off, a "no" is still taken and nothing is sent.
        code, line = work(desk, rules, journal, lambda: not live or killswitch.is_engaged(args.killswitch),
                          lambda: start_container(args.docker_compose, args.agents_dir, jobs.NAME, TIMEOUT), ready=live)
    if line:
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(runs.measured("mailgate", main))
