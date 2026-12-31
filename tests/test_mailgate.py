"""The mail gate (B345 to B347): only an approved email, from the listed account, to a listed address, once."""

import hashlib
import io
import json
import smtplib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    TextStringObject,
)

from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.mailgate import jobs, send
from agent_platform.agents.mailgate import rules as mail_rules
from agent_platform.host import mailgate as host
from agent_platform.identity import registry
from agent_platform.journal import Journal
from agent_platform.pages import notice
from agent_platform.pages.mail import Mail
from agent_platform.pages.roadmap import Refused

ROOT = Path(__file__).resolve().parents[1]
RULES = mail_rules.load(ROOT / "config/mail.yaml")


def _unasked_rules():
    """The rules as they were under B349. No type is marked so now (B430), and the guards still hold if one is."""
    data = yaml.safe_load((ROOT / "config/mail.yaml").read_text())
    data["types"]["oracle-test-notice"]["unasked"] = True
    return mail_rules.parse(data)
ORACLE = "security_test_notification_grp@oracle.com"
ME = "someone@example.org"


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "journal.db") as found:
        yield found


@pytest.fixture
def keys(tmp_path):
    folder = tmp_path / "keys"
    folder.mkdir()
    (folder / "owner.json").write_text(json.dumps({"address": ME}))
    return folder


def raw(**changed):
    draft = {"id": "abcdefghijkl", "type": "oracle-notice", "to": ORACLE, "subject": "Notice", "body": "Hello.",
             "at": "2026-12-29T10:00:00+00:00", **changed}
    return json.dumps(draft).encode()


def run(text, journal, keys, deliver, sha=None, rules=RULES):
    return jobs.gate(text, sha or hashlib.sha256(text).hexdigest(), rules, journal, keys, deliver)


def never(*_):
    raise AssertionError("nothing may be sent")


def test_an_allowed_email_goes_once_from_the_listed_account(journal, keys):
    sent = []
    assert run(raw(), journal, keys, lambda *a: sent.append(a))["state"] == "sent"
    assert sent == [("outlook", ORACLE, "Notice", "Hello.", None)]
    for again in (raw(), raw(body="Changed.")):  # the same draft, or the same name with other words
        assert run(again, journal, keys, never)["state"] == "refused"
    written = json.dumps([e.payload for e in journal.events()])
    assert ORACLE not in written and "Hello" not in written and "Notice" not in written


@pytest.mark.parametrize("changed", [
    {"to": "stranger@example.org"}, {"to": "owner"}, {"type": "newsletter"}, {"subject": "Hi\r\nBcc: x@example.org"},
    {"subject": ""}, {"body": ""}, {"body": "x" * 20_001}, {"id": "../etc"}, {"bcc": "x@example.org"},
    {"type": "platform-test"},  # a test may only go to the owner
])
def test_anything_the_rules_do_not_list_is_refused_even_when_approved(changed, journal, keys):
    assert run(raw(**changed), journal, keys, never)["state"] == "refused"
    assert not list(journal.events())


def test_a_draft_changed_after_approval_is_refused(journal, keys):
    seen = hashlib.sha256(raw()).hexdigest()
    assert run(raw(body="Something else."), journal, keys, never, sha=seen)["state"] == "refused"


def test_the_owner_address_comes_only_from_the_mac(journal, keys):
    sent = []
    assert run(raw(type="platform-test", to="owner"), journal, keys, lambda *a: sent.append(a))["state"] == "sent"
    assert sent[0][:2] == ("gmail", ME)
    assert ME not in (ROOT / "config/mail.yaml").read_text()


def test_the_daily_limit_holds(journal, keys):
    for n in range(RULES.daily_limit):
        assert run(raw(id="abcdefghij" + chr(97 + n) * 2), journal, keys, lambda *_: None)["state"] == "sent"
    assert "limit" in run(raw(id="zzzzzzzzzzzz"), journal, keys, never)["note"]


@pytest.mark.parametrize(("error", "state"), [(send.NotSent("no"), "failed"), (send.Unsure("lost"), "unsure"),
                                              (FileNotFoundError(), "failed")])
def test_a_failure_is_never_tried_again(error, state, journal, keys):
    def fail(*_):
        raise error

    assert run(raw(), journal, keys, fail)["state"] == state
    assert run(raw(), journal, keys, never)["state"] == "refused"


class Smtp:
    def __init__(self, breaks=None):
        self.breaks, self.sent = breaks or {}, []

    def _do(self, step):
        if step in self.breaks:
            raise self.breaks[step]

    def connect(self, host, port):
        assert (host, port) == ("smtp.gmail.com", 465)
        return 220, b""

    def login(self, *_):
        self._do("login")

    def send_message(self, message):
        self._do("send")
        self.sent.append(message)

    def close(self):
        pass


def test_gmail_sends_one_plain_message_and_says_when_it_cannot_tell(keys):
    (keys / "gmail.json").write_text(json.dumps({"address": "a@example.org", "app_password": "abcdabcdabcdabcd"}))
    smtp = Smtp()
    send.gmail(None, keys, ME, "Hi", "Words.", client=lambda: smtp)
    assert (smtp.sent[0]["To"], smtp.sent[0]["From"], smtp.sent[0]["Bcc"]) == (ME, "a@example.org", None)
    for breaks, expected in (({"login": smtplib.SMTPAuthenticationError(535, b"no")}, send.NotSent),
                             ({"login": OSError()}, send.NotSent), ({"send": smtplib.SMTPServerDisconnected()}, send.Unsure),
                             ({"send": smtplib.SMTPDataError(550, b"no")}, send.NotSent)):
        with pytest.raises(expected):
            send.gmail(None, keys, ME, "Hi", "Words.", client=lambda breaks=breaks: Smtp(breaks))


def test_outlook_asks_only_to_send_and_keeps_the_newer_sign_in(keys):
    (keys / "outlook.json").write_text(json.dumps({"address": "a@example.org", "client_id": "c", "refresh_token": "old"}))
    asked = []

    def request(identity, host, method, path, headers, body):
        asked.append((host, path, body))
        if host == send.LOGIN:
            return 200, json.dumps({"access_token": "t", "refresh_token": "new"}).encode()
        return 202, b""

    send.outlook(None, keys, ORACLE, "Hi", "Words.", request=request)
    assert b"Mail.Send" in asked[0][2] and b"Mail.Read" not in asked[0][2]
    assert asked[1][:2] == ("graph.microsoft.com", "/v1.0/me/sendMail")
    assert json.loads((keys / "outlook.json").read_text())["refresh_token"] == "new"


def test_outlook_tells_refused_from_unknown(keys):
    (keys / "outlook.json").write_text(json.dumps({"address": "a@example.org", "client_id": "c", "refresh_token": "old"}))

    def answering(mail):
        def request(identity, host, *_):
            if host == send.LOGIN:
                return 200, b'{"access_token": "t"}'
            if isinstance(mail, Exception):
                raise mail
            return mail, b""
        return request

    for mail, expected in ((403, send.NotSent), (503, send.Unsure), (OSError(), send.Unsure),
                           (ApplianceError("off", 403), send.NotSent)):
        with pytest.raises(expected):
            send.outlook(None, keys, ORACLE, "Hi", "Words.", request=answering(mail))


@pytest.fixture
def desk(tmp_path):
    for name in ("outbox", "decisions", "agent/ask", "agent/answer"):
        (tmp_path / name).mkdir(parents=True)
    return host.Desk(tmp_path / "outbox", tmp_path / "decisions", tmp_path / "agent", tmp_path / "mail.jsonl")


def gate_run(desk, journal, keys, deliver, private=None):
    """Stands in for the container: what it does with the file it is handed."""
    def start():
        ask = json.loads((desk.agent / "ask" / jobs.ASK).read_text())
        answer = jobs.gate(ask["draft"].encode(), ask["sha256"], RULES, journal, keys, deliver, private=private,
                           **({"now": lambda: DAY} if private else {}))
        (desk.agent / "answer" / jobs.ANSWER).write_text(json.dumps(answer))
        return 0
    return start


def approve(desk, say="send"):
    page = Mail(desk.outbox, desk.decisions)
    desk.status(RULES, True)
    shown = page.view()["drafts"][0]
    page.decide({"id": shown["id"], "sha256": shown["sha256"], "say": say})
    return page


def test_from_draft_to_sent(desk, journal, keys):
    host.draft(desk.outbox, RULES, "oracle-notice", ORACLE, "Notice", "Hello.")
    assert host.work(desk, RULES, journal, lambda: False, never) == (0, "")  # a draft alone does nothing
    page = approve(desk)
    sent = []
    assert host.work(desk, RULES, journal, lambda: False, gate_run(desk, journal, keys, lambda *a: sent.append(a))) == (0, "1 sent")
    assert len(sent) == 1
    view = page.view()
    assert view["drafts"] == [] and view["done"][0]["state"] == "sent"


def test_a_rejected_draft_is_never_sent(desk, journal):
    host.draft(desk.outbox, RULES, "oracle-notice", ORACLE, "Notice", "Hello.")
    approve(desk, "reject")
    assert host.work(desk, RULES, journal, lambda: False, never) == (0, "1 rejected")


def test_while_sending_is_off_a_no_is_still_taken(desk, journal):
    host.draft(desk.outbox, RULES, "oracle-notice", ORACLE, "Notice", "Hello.")
    page = Mail(desk.outbox, desk.decisions)
    desk.status(RULES, False)
    shown = page.view()["drafts"][0]
    page.decide({"id": shown["id"], "sha256": shown["sha256"], "say": "reject"})
    assert host.work(desk, RULES, journal, lambda: True, never, ready=False) == (0, "1 rejected")
    assert page.view()["ready"] is False


def test_approved_email_waits_for_the_kill_switch(desk, journal):
    host.draft(desk.outbox, RULES, "oracle-notice", ORACLE, "Notice", "Hello.")
    approve(desk)
    assert "waits" in host.work(desk, RULES, journal, lambda: True, never)[1]
    assert list(desk.decisions.glob("*.json"))


def test_a_run_that_does_not_start_leaves_the_draft_to_be_approved_again(desk, journal):
    host.draft(desk.outbox, RULES, "oracle-notice", ORACLE, "Notice", "Hello.")
    approve(desk)
    code, line = host.work(desk, RULES, journal, lambda: False, lambda: 1)
    assert code == 1 and "Nothing was sent" in line
    assert list((desk.outbox / "drafts").glob("*.json")) and not list(desk.decisions.glob("*.json"))


def test_a_run_that_dies_after_sending_is_not_repeated(desk, journal, keys):
    host.draft(desk.outbox, RULES, "oracle-notice", ORACLE, "Notice", "Hello.")
    approve(desk)

    def die():
        ask = json.loads((desk.agent / "ask" / jobs.ASK).read_text())
        journal.append(jobs.ACTOR, jobs.SENDING, {"sha256": ask["sha256"]})
        return 137

    assert host.work(desk, RULES, journal, lambda: False, die) == (0, "1 unsure")
    assert not list((desk.outbox / "drafts").glob("*.json"))


def test_the_page_approves_only_what_it_showed_and_only_while_sending_is_on(desk):
    host.draft(desk.outbox, RULES, "oracle-notice", ORACLE, "Notice", "Hello.")
    page = Mail(desk.outbox, desk.decisions)
    desk.status(RULES, False)
    shown = page.view()["drafts"][0]
    with pytest.raises(Refused):
        page.decide({"id": shown["id"], "sha256": shown["sha256"], "say": "send"})
    desk.status(RULES, True)
    with pytest.raises(Refused):
        page.decide({"id": shown["id"], "sha256": "0" * 64, "say": "send"})
    assert not desk.decisions.exists() or not list(desk.decisions.iterdir())


def test_only_the_gate_sees_the_sign_ins_and_only_the_page_can_say_yes():
    agents = yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]
    pages = yaml.safe_load((ROOT / "mac/pages/compose.yaml").read_text())["services"]["pages"]
    assert [n for n, s in agents.items() if any("mailgate/keys" in v for v in s["volumes"])] == ["mailgate"]
    # The page sees your details for the Oracle notice, to show them to you, and no sign-in.
    assert [v for v in pages["volumes"] if "private" in v or "keys" in v or "mailgate" in v] == ["../notice:/private:ro"]
    assert "./outbox:/outbox:ro" in pages["volumes"]
    assert not any("state" in v or "outbox" in v for s in agents.values() for v in s["volumes"])


def test_only_it_may_reach_a_mail_server():
    reg = registry.load()
    gate = reg.agents["mailgate"]
    assert gate.live and gate.permission_level == 2 and gate.services == ("journal-own",)
    assert [a.name for a in reg.agents.values() if set(registry.MAIL_PORTS) & set(a.egress)] == ["mailgate"]


def test_the_account_questions_keep_nothing_malformed(tmp_path):
    host.account(tmp_path, "gmail", ask=lambda _: "a@example.org", hidden=lambda _: "abcd efgh ijkl mnop")
    assert (tmp_path / "gmail.json").stat().st_mode & 0o777 == 0o600
    with pytest.raises(SystemExit):
        host.account(tmp_path, "owner", ask=lambda _: "not an address")


def test_microsoft_sign_in_waits_for_you():
    answers = iter([{"device_code": "d", "message": "Go to…", "interval": 1, "expires_in": 30},
                    {"error": "authorization_pending"}, {"refresh_token": "r"}])
    assert host.microsoft_sign_in("c", post=lambda *_: next(answers), wait=lambda _: None, say=lambda _: None) == "r"


def test_old_sends_leave_the_daily_limit(journal, keys):
    for n in range(RULES.daily_limit):
        run(raw(id="abcdefghij" + chr(97 + n) * 2), journal, keys, lambda *_: None)
    later = datetime.now(UTC) + timedelta(hours=25)
    text = raw(id="zzzzzzzzzzzz")
    assert jobs.gate(text, hashlib.sha256(text).hexdigest(), RULES, journal, keys, lambda *_: None,
                     now=lambda: later)["state"] == "sent"


# --- the Oracle notice, with its form and your details (B348) ----------------------------------

YOU = {key: f"x-{key}" for key in notice.PRIVATE} | {
    "first_name": "Pat", "tenancy": "secretten", "home_ip": "1.1.1.1", "private_ip": "10.0.0.2", "tailnet_ip": "10.0.0.3"}
DAY = datetime(2027, 1, 4, 12, tzinfo=UTC)


def blank_form(path, names):
    """A small PDF with one text field of each name, standing in for Oracle's."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    refs = ArrayObject()
    for n, name in enumerate(names):
        field = DictionaryObject({
            NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"),
            NameObject("/FT"): NameObject("/Tx"), NameObject("/T"): TextStringObject(name),
            NameObject("/DA"): TextStringObject("/Helv 8 Tf 0 g"),
            NameObject("/Rect"): ArrayObject([FloatObject(v) for v in (20, 20 + 15 * n, 500, 33 + 15 * n)])})
        refs.append(writer._add_object(field))
    page[NameObject("/Annots")] = refs
    writer._root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/Fields"): refs})
    with path.open("wb") as out:
        writer.write(out)


@pytest.fixture
def private(tmp_path):
    folder = tmp_path / "private"
    folder.mkdir()
    (folder / notice.DETAILS).write_text(json.dumps(YOU))
    blank_form(folder / notice.BLANK, notice.fields(YOU, "2027-01-18", "today"))
    return folder


def notice_draft(desk, private, start=""):
    name = host.draft(desk.outbox, RULES, "oracle-test-notice", ORACLE, "", "", now=lambda: DAY, start=start)
    return (desk.outbox / "drafts" / f"{name}.json").read_bytes()


@pytest.mark.parametrize(("sent", "start"), [("2026-12-31", "2027-01-11"), ("2027-01-04", "2027-01-18"),
                                             ("2027-01-08", "2027-01-18"), ("2027-01-11", "2027-01-25")])
def test_testing_starts_five_full_working_days_after_sending(sent, start):
    assert notice.earliest_start(date.fromisoformat(sent)).isoformat() == start


def test_the_notice_carries_the_filled_form_and_keeps_your_details_out_of_everything_else(desk, journal, keys, private):
    text = notice_draft(desk, private)
    sent = []
    done = jobs.gate(text, notice.fingerprint(text, private), RULES, journal, keys, lambda *a: sent.append(a),
                     now=lambda: DAY, private=private)
    assert done["state"] == "sent", done["note"]
    provider, to, subject, body, (name, data) = sent[0]
    assert (provider, to, name) == ("outlook", ORACLE, notice.ATTACHMENT)
    assert "18 January 2027 to 22 January 2027" in subject and body.endswith("Pat\n")
    filled = PdfReader(io.BytesIO(data)).get_fields()
    assert filled["22"]["/V"].splitlines()[1] == "Tenancy name: secretten"
    assert filled["23"]["/V"].startswith("Home public IP: 1.1.1.1")
    kept = text.decode() + json.dumps([e.payload for e in journal.events()]) + json.dumps(done)
    assert not [value for value in ("Pat", "secretten", "1.1.1.1", "x-last_name") if value in kept]


def test_the_form_goes_with_its_own_words_only_and_no_other_type_may_have_one(desk, journal, keys, private):
    held = json.loads(notice_draft(desk, private))
    for changed in ({"body": "Something else."}, {"subject": "Hi"}, {"type": "oracle-notice"}, {"start": "2027-01-19"}):
        text = json.dumps({**held, **changed}).encode()
        done = jobs.gate(text, notice.fingerprint(text, private), RULES, journal, keys, never, now=lambda: DAY, private=private)
        assert done["state"] == "refused", changed


def test_a_yes_covers_your_details_and_the_dates(desk, journal, keys, private):
    text = notice_draft(desk, private)
    seen = notice.fingerprint(text, private)
    (private / notice.DETAILS).write_text(json.dumps(YOU | {"tenancy": "other"}))
    assert jobs.gate(text, seen, RULES, journal, keys, never, now=lambda: DAY, private=private)["state"] == "refused"
    late = lambda: datetime(2027, 1, 12, tzinfo=UTC)  # approved too late for that start
    done = jobs.gate(text, notice.fingerprint(text, private), RULES, journal, keys, never, now=late, private=private)
    assert done["state"] == "refused" and "earliest start" in done["note"]


def test_the_page_shows_the_real_values_and_approves_the_notice(desk, journal, keys, private):
    notice_draft(desk, private)
    desk.private = private
    desk.status(RULES, True)
    page = Mail(desk.outbox, desk.decisions, private)
    shown = page.view()["drafts"][0]
    assert ["Lsst name", "x-last_name"] in [list(f) for f in shown["fields"]] and shown["body"].endswith("Pat\n")
    assert "Pat" not in (desk.outbox / "status.json").read_text()
    page.decide({"id": shown["id"], "sha256": shown["sha256"], "say": "send"})
    sent = []
    assert host.work(desk, RULES, journal, lambda: False, gate_run(desk, journal, keys, lambda *a: sent.append(a), private),
                     now=lambda: DAY) == (0, "1 sent")
    assert "Pat" not in (desk.kept).read_text() and len(sent) == 1
    missing = Mail(desk.outbox, desk.decisions, private.parent / "gone")
    notice_draft(desk, private)
    shown = missing.view()["drafts"][0]
    with pytest.raises(Refused):
        missing.decide({"id": shown["id"], "sha256": shown["sha256"], "say": "send"})


def test_your_details_are_asked_once_and_checked(tmp_path, capsys):
    blank = tmp_path / "oracle-form.test"
    blank.write_bytes(b"%PDF-1.7 stand-in")
    answers = list(YOU.values())
    host.details(tmp_path, blank, ask=lambda _: answers.pop(0))
    assert notice.read_details(tmp_path) == YOU
    assert (tmp_path / notice.DETAILS).stat().st_mode & 0o777 == 0o600
    host.details(tmp_path, blank, ask=lambda _: "")  # Enter keeps each
    assert notice.read_details(tmp_path) == YOU
    with pytest.raises(SystemExit):
        host.details(tmp_path, blank, ask=lambda q: "192.168.1.4" if q.startswith("Home internet") else "")


def test_the_filled_form_is_attached_to_both_kinds_of_send(keys):
    message = send._message("a@example.org", ME, "Hi", "Words.", ("form.pdf", b"%PDF"))
    assert [p.get_filename() for p in message.iter_attachments()] == ["form.pdf"]
    (keys / "outlook.json").write_text(json.dumps({"address": "a@example.org", "client_id": "c", "refresh_token": "old"}))
    seen = []

    def request(identity, host_name, method, path, headers, body):
        seen.append(body)
        return (200, json.dumps({"access_token": "t"}).encode()) if host_name == send.LOGIN else (202, b"")

    send.outlook(None, keys, ORACLE, "Hi", "Words.", ("form.pdf", b"%PDF"), request=request)
    assert json.loads(seen[1])["message"]["attachments"][0]["contentBytes"] == "JVBERg=="


def test_nothing_goes_without_a_yes():
    """B430. A type marked to go unasked would be a change to config/mail.yaml, and this fails on it."""
    assert not [name for name, kind in RULES.types.items() if kind.unasked]


def test_oracles_notice_goes_without_a_yes_and_nothing_else_does(desk, journal, keys, private):
    desk.private = private
    other = host.draft(desk.outbox, _unasked_rules(), "platform-test", "owner", "Hi", "Testing.")
    notice_draft(desk, private)
    delivered = []
    host.work(desk, _unasked_rules(), journal, lambda: False, gate_run(desk, journal, keys, lambda *a: delivered.append(a), private))
    assert len(delivered) == 1
    assert [p.stem for p in (desk.outbox / "drafts").glob("*.json")] == [other]


def test_a_no_to_oracles_notice_is_kept_although_it_needs_no_yes(desk, journal, private):
    desk.private = private
    notice_draft(desk, private)
    desk.status(_unasked_rules(), True)
    page = Mail(desk.outbox, desk.decisions, private)
    shown = page.view()["drafts"][0]
    page.decide({"id": shown["id"], "sha256": shown["sha256"], "say": "reject"})
    assert host.work(desk, _unasked_rules(), journal, lambda: False, never) == (0, "1 rejected")


def test_the_notice_still_waits_for_the_kill_switch(desk, journal, private):
    desk.private = private
    notice_draft(desk, private)
    assert "waits" in host.work(desk, _unasked_rules(), journal, lambda: True, never)[1]


def test_a_second_notice_to_oracle_within_30_days_waits_for_you(desk, journal, keys, private):
    desk.private = private
    delivered = []
    for _ in range(2):
        notice_draft(desk, private)
        host.work(desk, _unasked_rules(), journal, lambda: False, gate_run(desk, journal, keys, lambda *a: delivered.append(a), private))
    assert len(delivered) == 1
    assert len(list((desk.outbox / "drafts").glob("*.json"))) == 1


def test_only_a_form_with_fixed_words_may_go_without_a_yes():
    data = yaml.safe_load((ROOT / "config/mail.yaml").read_text())
    data["types"]["platform-test"]["unasked"] = True
    with pytest.raises(mail_rules.Refused):
        mail_rules.parse(data)
