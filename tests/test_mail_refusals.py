"""What stops an email: the ways the mail gate and its parts say no (B345 to B349).

Each test here covers a fault that the fault check (B428) made on purpose and no test noticed.
"""

import copy
import json
from datetime import UTC, date, datetime, timedelta

import pytest
import yaml
from test_mailgate import (  # noqa: F401 - fixtures
    DAY,
    ME,
    ORACLE,
    ROOT,
    RULES,
    YOU,
    Smtp,
    approve,
    blank_form,
    desk,
    gate_run,
    journal,
    keys,
    never,
    notice_draft,
    private,
    raw,
    run,
)

from agent_platform.agents.appliance import ApplianceError
from agent_platform.agents.mailgate import __main__ as container
from agent_platform.agents.mailgate import fill, jobs, send
from agent_platform.agents.mailgate import rules as mail_rules
from agent_platform.appliance import killswitch
from agent_platform.host import mailgate as host
from agent_platform.journal import Journal
from agent_platform.pages import notice
from agent_platform.pages.mail import MOST_BYTES, Mail
from agent_platform.pages.roadmap import Refused

SHA = "0" * 64
AGENTS = yaml.safe_load((ROOT / "config/agents.yaml").read_text())


def waiting(desk):
    return list((desk.outbox / "drafts").glob("*.json"))


def one_draft(desk):
    host.draft(desk.outbox, RULES, "oracle-notice", ORACLE, "Notice", "Hello.")
    return waiting(desk)[0]


# --- your yes or no ----------------------------------------------------------------------------

@pytest.mark.parametrize("found", [
    ["id", "sha256", "say"], {"id": "abcdefghijkl", "sha256": SHA}, {"id": "abcdefghijkl", "sha256": SHA, "say": "maybe"},
    {"id": "abcdefghijkl", "sha256": 1, "say": "send"}, {"id": "zzzzzzzzzzzz", "sha256": SHA, "say": "send"},
])
def test_a_decision_the_page_did_not_make_is_no_decision(tmp_path, found):
    path = tmp_path / "abcdefghijkl.json"
    path.write_text(json.dumps(found))
    assert host.read_decision(path) is None


def test_a_decision_is_a_small_plain_file(tmp_path):
    good = json.dumps({"id": "abcdefghijkl", "sha256": SHA, "say": "send"})
    path = tmp_path / "abcdefghijkl.json"
    path.write_text(good)
    assert host.read_decision(path)["say"] == "send"
    path.write_text(good + " " * 1000)
    assert host.read_decision(path) is None
    (tmp_path / "elsewhere").write_text(good)
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert host.read_decision(path) is None


def test_a_decision_that_makes_no_sense_or_has_no_draft_is_cleared_away(desk, journal):
    held = one_draft(desk)
    (desk.decisions / held.name).write_text("send it")
    assert host.work(desk, RULES, journal, lambda: False, never) == (0, "")
    approve(desk)
    held.unlink()
    assert host.work(desk, RULES, journal, lambda: False, never) == (0, "")
    assert not list(desk.decisions.iterdir())


def test_a_draft_changed_after_you_read_it_stays_unsent(desk, journal):
    held = one_draft(desk)
    approve(desk)
    held.write_text(held.read_text().replace("Hello.", "Goodbye."))
    assert host.work(desk, RULES, journal, lambda: False, never) == (0, "")
    assert held.exists() and not list(desk.decisions.iterdir()), "it waits for you to read it again"


def test_a_draft_under_another_ones_name_is_thrown_away(desk, journal):
    text = raw()
    (desk.outbox / "drafts").mkdir()
    (desk.outbox / "drafts/zzzzzzzzzzzz.json").write_bytes(text)
    (desk.decisions / "zzzzzzzzzzzz.json").write_text(
        json.dumps({"id": "zzzzzzzzzzzz", "sha256": notice.fingerprint(text, None), "say": "send"}))
    assert host.work(desk, RULES, journal, lambda: False, never) == (0, "")
    assert not waiting(desk) and not list(desk.decisions.iterdir())


# --- what became of it -------------------------------------------------------------------------

def last(desk):
    held = json.loads(desk.kept.read_text().splitlines()[-1])
    return held["state"], held["note"]


@pytest.mark.parametrize(("journalled", "answer", "expected"), [
    ([jobs.SENDING, jobs.SENT], {"state": "sent", "note": ""}, "sent"),
    ([jobs.SENDING, jobs.SENT], None, "sent"),
    ([jobs.SENDING], {"state": "sent", "note": ""}, "unsure"),  # it says sent, and the journal doesn't
    ([jobs.SENDING], {"state": "failed", "note": "Gmail refused it"}, "failed"),
    ([], {"state": "refused", "note": "the limit is reached"}, "refused"),
])
def test_the_journal_decides_whether_it_was_sent(desk, journal, journalled, answer, expected):
    one_draft(desk)
    approve(desk)

    def start():
        sha = json.loads((desk.agent / "ask" / jobs.ASK).read_text())["sha256"]
        for kind in journalled:
            journal.append(jobs.ACTOR, kind, {"sha256": sha})
        if answer:
            (desk.agent / "answer" / jobs.ANSWER).write_text(json.dumps({"sha": sha, **answer}))
        return 0

    assert host.work(desk, RULES, journal, lambda: False, start) == (0, f"1 {expected}")
    state, note = last(desk)
    assert state == expected
    assert note == ("The run stopped. It may have gone: check the account." if expected == "unsure" else (answer or {"note": ""})["note"])


@pytest.mark.parametrize(("journalled", "expected", "note"), [
    ([jobs.SENDING, jobs.SENT], "sent", ""), ([jobs.SENDING], "unsure", "check the account")])
def test_an_email_found_already_tried_is_not_sent_again(desk, journal, journalled, expected, note):
    held = one_draft(desk)
    approve(desk)
    for kind in journalled:
        journal.append(jobs.ACTOR, kind, {"sha256": notice.fingerprint(held.read_bytes(), None)})
    assert host.work(desk, RULES, journal, lambda: False, never) == (0, f"1 {expected}")
    assert last(desk)[1].endswith(f"{note}." if note else "")
    assert bool(last(desk)[1]) == bool(note)


def test_only_the_gates_own_record_of_this_email_counts(journal):
    journal.append("spiffe://platform/agent/news", jobs.SENT, {"sha256": SHA})
    journal.append(jobs.ACTOR, jobs.SENT, {"sha256": "1" * 64})
    assert host._tried(journal, SHA) is None


def test_an_answer_is_a_small_plain_file_about_this_email(tmp_path):
    path = tmp_path / jobs.ANSWER
    good = {"sha": SHA, "state": "failed", "note": "no"}
    path.write_text(json.dumps(good))
    assert host._answer(path, SHA) == ("failed", "no")
    for bad in (json.dumps(good | {"sha": "1" * 64}), json.dumps(good | {"state": "fine"}), json.dumps(good) + " " * 10_000):
        path.write_text(bad)
        assert host._answer(path, SHA) is None
    (tmp_path / "elsewhere").write_text(json.dumps(good))
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert host._answer(path, SHA) is None


# --- one a month without your Send (B349) ------------------------------------------------------

@pytest.mark.parametrize(("change", "counts"), [
    ({}, True), ({"actor": "spiffe://platform/agent/news"}, False), ({"days": 31}, False),
    ({"type": "oracle-notice"}, False), ({"to_owner": True}, False), ({"failed": {"unsure": False}}, False),
    ({"failed": {"unsure": True}}, True),  # it may have gone
])
def test_which_earlier_emails_make_the_next_one_wait(journal, change, counts):
    record = {"sha256": SHA, "type": change.get("type", "oracle-test-notice"), "to_owner": change.get("to_owner", False)}
    journal.append(change.get("actor", jobs.ACTOR), jobs.SENDING, record, at=(DAY - timedelta(days=change.get("days", 1))).isoformat())
    if "failed" in change:
        journal.append(jobs.ACTOR, jobs.FAILED, record | change["failed"])
    since = (DAY - timedelta(days=host.UNASKED_DAYS)).isoformat()
    assert host._sent_outside_lately(journal, "oracle-test-notice", since) is counts


# --- the command on the Mac --------------------------------------------------------------------

@pytest.fixture
def mac(tmp_path, monkeypatch, desk, private):
    """`run` as launchd starts it, with `live` and `kill` to set and a list of the containers started."""
    started = []
    monkeypatch.setattr(host, "start_container", lambda compose, folder, name, timeout: started.append((folder, name)) or 1)
    (tmp_path / "agents").mkdir()
    (desk.agent).rename(tmp_path / "agents/mailgate")

    def go(live=True, kill=False):
        agents = copy.deepcopy(AGENTS)
        next(a for a in agents["agents"] if a["name"] == "mailgate")["live"] = live
        (tmp_path / "agents.json").write_text(json.dumps(agents))
        killswitch.set_state(tmp_path / "kill.json", kill)
        code = host.main(["run", "--registry", str(tmp_path / "agents.json"), "--rules", str(ROOT / "config/mail.yaml"),
                          "--journal", str(tmp_path / "mac.db"), "--killswitch", str(tmp_path / "kill.json"),
                          "--agents-dir", str(tmp_path / "agents"), "--outbox", str(desk.outbox),
                          "--decisions", str(desk.decisions), "--kept", str(desk.kept), "--private", str(private)])
        return code, started, json.loads((desk.outbox / "status.json").read_text())["ready"] if code == 0 else None
    return go


@pytest.mark.parametrize(("live", "kill"), [(True, True), (False, False), (False, True)])
def test_nothing_starts_with_the_kill_switch_on_or_the_agent_off(mac, desk, capsys, live, kill):
    one_draft(desk)
    approve(desk)
    assert mac(live, kill) == (0, [], live)
    assert "waits" in capsys.readouterr().out and waiting(desk)


def test_with_both_right_the_gate_starts_once(mac, desk, tmp_path, capsys):
    assert mac() == (0, [], True)
    assert capsys.readouterr().out == "", "nothing to do, nothing in the log"
    one_draft(desk)
    approve(desk)
    assert mac()[:2] == (1, [(tmp_path / "agents", "mailgate")])
    assert "Nothing was sent" in capsys.readouterr().out


def write(desk, capsys, *words):
    code = host.main(["draft", "--outbox", str(desk.outbox), "--rules", str(ROOT / "config/mail.yaml"), *words])
    return code, capsys.readouterr().out


def test_a_draft_from_the_command_line(desk, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", type("In", (), {"read": lambda self: "Words."})())
    code, said = write(desk, capsys, "platform-test", "owner")
    assert code == 1 and "needs a subject" in said and not (desk.outbox / "drafts").exists()
    code, said = write(desk, capsys, "platform-test", "owner", "Hi")
    assert code == 0 and "on the mail page" in said
    assert json.loads(waiting(desk)[0].read_text())["body"] == "Words."
    code, said = write(desk, capsys, "nothing-listed", "owner", "Hi")
    assert code == 1 and "isn't listed" in said


def test_the_notice_from_the_command_line_waits_on_the_mail_page(desk, capsys):
    code, said = write(desk, capsys, "oracle-test-notice", "owner")
    assert code == 0 and "on the mail page" in said and "without your Send" not in said
    assert "nmap" in json.loads(waiting(desk)[0].read_text())["body"], "the notice's own words"
    code, said = write(desk, capsys, "oracle-test-notice", "owner", "2027-01-19")
    assert code == 1 and "Monday" in said, "for a form, the last word is the start date"


# --- setting it up -----------------------------------------------------------------------------

@pytest.mark.parametrize("answers", [
    [{"error": "invalid_client"}], [{"device_code": "d", "message": "Go"}, {"error": "access_denied"}, {"refresh_token": "r"}]])
def test_a_refused_microsoft_sign_in_stops_at_once(answers):
    left = iter(answers)
    with pytest.raises(SystemExit, match="Microsoft said"):
        host.microsoft_sign_in("c", post=lambda *_: next(left), wait=lambda _: None, say=lambda _: None)


CLIENT = "01234567-89ab-cdef-0123-456789abcdef"


@pytest.mark.parametrize(("which", "typed", "good"), [
    ("gmail", "abcdabcdabcdabcd", True), ("gmail", "abcdabcdabcdabc", False), ("gmail", "abcdabcdabcdabc1", False),
    ("outlook", CLIENT, True), ("outlook", CLIENT[:-1], False), ("outlook", CLIENT[:-1] + "z", False)])
def test_an_app_password_and_an_application_id_are_checked(tmp_path, which, typed, good):
    def go():
        host.account(tmp_path, which, ask=lambda q: "a@example.org" if "address" in q else typed, hidden=lambda _: typed,
                     sign_in=lambda client: f"token for {client}")

    if not good:
        with pytest.raises(SystemExit, match="Nothing was changed"):
            go()
        assert not list(tmp_path.iterdir())
        return
    go()
    kept = json.loads((tmp_path / f"{which}.json").read_text())
    assert kept == {"address": "a@example.org"} | (
        {"app_password": typed} if which == "gmail" else {"client_id": typed, "refresh_token": f"token for {typed}"})


@pytest.mark.parametrize(("name", "data"), [
    ("form.pdf", b"%PDF-1.7"), ("oracle-form.x", b"PK a zip"), ("oracle-form.x", b"%PDF" + b" " * notice.MOST_FORM)])
def test_only_oracles_form_is_kept(tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    with pytest.raises(SystemExit, match="Nothing was changed"):
        host.details(tmp_path, tmp_path / name, ask=lambda q: never())
    assert not (tmp_path / notice.DETAILS).exists()


@pytest.mark.parametrize("surname", ["", "x" * 101, "two\nlines"])
def test_a_missing_or_odd_detail_keeps_nothing(tmp_path, surname):
    form = tmp_path / "oracle-form.x"
    form.write_bytes(b"%PDF-1.7")
    given = YOU | {"last_name": surname}
    asked = {f"{question}: ": given[key] for key, question in notice.PRIVATE.items()}
    with pytest.raises(SystemExit, match="surname is needed"):
        host.details(tmp_path, form, ask=asked.__getitem__)
    assert not (tmp_path / notice.DETAILS).exists()


def test_a_kept_detail_is_offered_back(tmp_path):
    form = tmp_path / "oracle-form.x"
    form.write_bytes(b"%PDF-1.7")
    (tmp_path / notice.DETAILS).write_text(json.dumps(YOU))
    asked = []
    host.details(tmp_path, form, ask=lambda q: asked.append(q) or "")
    assert "First name [Pat]: " in asked


# --- the rules ---------------------------------------------------------------------------------

def changed_rules(change):
    data = yaml.safe_load((ROOT / "config/mail.yaml").read_text())
    change(data)
    return data


@pytest.mark.parametrize("change", [
    lambda d: d.pop("daily_limit"), lambda d: d.update(version=2), lambda d: d.update(extra=1),
    lambda d: d.update(daily_limit=51), lambda d: d.update(daily_limit=-1), lambda d: d.update(daily_limit=True),
    lambda d: d["accounts"].update({"Bad Name": d["accounts"]["platform"]}),
    lambda d: d["accounts"]["platform"].update(provider="post"), lambda d: d["accounts"]["platform"].update(password="x"),
    lambda d: d["types"].update({"Bad Name": d["types"]["platform-test"]}),
    lambda d: d["types"]["platform-test"].update(account="nobody"), lambda d: d["types"]["platform-test"].update(bcc="x"),
    lambda d: d["types"]["platform-test"].update(to=[]), lambda d: d["types"]["platform-test"].update(to=["owner", "*@oracle.com"]),
    lambda d: d["types"]["platform-test"].update(to=[1]), lambda d: d["types"]["oracle-test-notice"].update(form="another"),
])
def test_a_mistake_in_the_rules_stops_all_sending(change):
    with pytest.raises(mail_rules.Refused):
        mail_rules.parse(changed_rules(change))


def test_rules_that_are_not_rules_at_all():
    for data in (None, [], "version daily_limit accounts types"):
        with pytest.raises(mail_rules.Refused):
            mail_rules.parse(data)


def test_the_rules_are_read_only_from_their_own_file(tmp_path):
    data = changed_rules(lambda d: None)
    (tmp_path / "mail.json").write_text(json.dumps(data, indent="\t"))  # tabs, which YAML refuses
    assert mail_rules.load(tmp_path / "mail.json") == RULES
    (tmp_path / "other.json").write_text(json.dumps(data))
    with pytest.raises(mail_rules.Refused):
        mail_rules.load(tmp_path / "other.json")


def test_an_oversized_draft_is_refused_unread():
    with pytest.raises(mail_rules.Refused, match="too big"):
        mail_rules.check(RULES, raw() + b" " * mail_rules.MOST_DRAFT)


# --- the gate and the two mail companies -------------------------------------------------------

def test_a_broken_address_of_your_own_is_refused(journal, keys):
    (keys / "owner.json").write_text(json.dumps({"address": f"{ME}, other@example.org"}))
    done = run(raw(type="platform-test", to="owner"), journal, keys, never)
    assert done["state"] == "refused" and "isn't set up" in done["note"]


@pytest.mark.parametrize(("error", "unsure"), [(send.NotSent("no"), False), (send.Unsure("lost"), True)])
def test_the_journal_says_whether_a_failure_is_certain(journal, keys, error, unsure):
    def fail(*_):
        raise error

    run(raw(), journal, keys, fail)
    assert [e.payload["unsure"] for e in journal.events(kind=jobs.FAILED)] == [unsure]


@pytest.mark.parametrize("gone", [notice.DETAILS, notice.BLANK, "all"])
def test_the_notice_needs_your_details_and_the_form(desk, journal, keys, private, gone):
    text = notice_draft(desk, private)
    folder = None if gone == "all" else private
    if folder:
        (private / gone).unlink()
    done = jobs.gate(text, notice.fingerprint(text, folder), RULES, journal, keys, never, now=lambda: DAY, private=folder)
    assert done["state"] == "refused" and "aren't set up" in done["note"]


def test_a_form_that_is_too_big_or_has_changed_is_refused(private):
    with pytest.raises(mail_rules.Refused, match="may have changed"):
        fill.filled(private, {"A field Oracle took out": "x"})
    with (private / notice.BLANK).open("ab") as out:
        out.write(b" " * notice.MOST_FORM)
    with pytest.raises(mail_rules.Refused, match="too big"):
        fill.filled(private, {})


def test_gmail_that_does_not_answer_is_not_logged_in_to(keys):
    (keys / "gmail.json").write_text(json.dumps({"address": "a@example.org", "app_password": "abcdabcdabcdabcd"}))
    smtp = Smtp()
    smtp.connect = lambda *_: (421, b"busy")
    with pytest.raises(send.NotSent, match="didn't answer"):
        send.gmail(None, keys, ME, "Hi", "Words.", client=lambda: smtp)
    assert smtp.sent == []


def test_a_refused_microsoft_sign_in_sends_nothing(keys):
    (keys / "outlook.json").write_text(json.dumps({"address": "a@example.org", "client_id": "c", "refresh_token": "old"}))
    asked = []

    def request(identity, name, *_):
        asked.append(name)
        return 400, b'{"error": "invalid_grant"}'

    with pytest.raises(send.NotSent, match="Sign in again"):
        send.outlook(None, keys, ORACLE, "Hi", "Words.", request=request)
    assert asked == [send.LOGIN]


@pytest.fixture
def box(tmp_path, monkeypatch, keys, private, journal):
    """The gate's own container, with a pretend gateway and mail company."""
    sent = []
    for name in ("config", "ask", "answer"):
        (tmp_path / name).mkdir()
    (tmp_path / "config/mail.json").write_text(json.dumps(yaml.safe_load((ROOT / "config/mail.yaml").read_text())))
    identity = type("I", (), {"wait": lambda self, seconds: None})()
    monkeypatch.setattr(container, "Identity", lambda path: identity)
    monkeypatch.setattr(container, "Appliance", lambda who: type("A", (), {"identity": who})())
    monkeypatch.setattr(container, "RemoteJournal", lambda *_: journal)
    monkeypatch.setitem(send.SENDERS, "outlook", lambda who, folder, *email: sent.append(email))
    (tmp_path / "ask" / jobs.ASK).write_text(json.dumps({"draft": raw().decode(), "sha256": notice.fingerprint(raw(), None)}))

    def go(live=True, refuse=None):
        agents = copy.deepcopy(AGENTS)
        next(a for a in agents["agents"] if a["name"] == "mailgate")["live"] = live
        (tmp_path / "config/agents.json").write_text(json.dumps(agents))
        if refuse is not None:
            def wait(self, seconds):
                raise ApplianceError("refused", refuse)
            type(identity).wait = wait
        code = container.main([x for name in ("config", "ask", "answer", "keys", "private") for x in (f"--{name}", str(tmp_path / name))])
        answer = tmp_path / "answer" / jobs.ANSWER
        return code, sent, json.loads(answer.read_text())["state"] if answer.exists() else None
    return go


def test_the_container_sends_the_one_email_it_was_given(box):
    assert box() == (0, [(ORACLE, "Notice", "Hello.", None)], "sent")


def test_the_container_does_nothing_when_switched_off(box):
    assert box(live=False) == (1, [], None)


@pytest.mark.parametrize(("status", "code"), [(403, container.REFUSED), (503, 1)])
def test_the_container_says_when_the_gateway_refused_it(box, status, code):
    assert box(refuse=status) == (code, [], None)


# --- the page ----------------------------------------------------------------------------------

@pytest.mark.parametrize("change", [{"id": "zzzzzzzzzzzz"}, {"body": 1}, {"body": "x" * MOST_BYTES}])
def test_the_page_shows_no_draft_it_cannot_trust(desk, change):
    held = one_draft(desk)
    page = Mail(desk.outbox, desk.decisions)
    assert len(page.view()["drafts"]) == 1
    held.write_text(json.dumps(json.loads(held.read_text()) | change))
    assert page.view()["drafts"] == []


@pytest.mark.parametrize("change", [{"say": "maybe"}, {"extra": "x"}])
def test_the_page_takes_only_a_yes_or_a_no(desk, change):
    one_draft(desk)
    desk.status(RULES, True)
    page = Mail(desk.outbox, desk.decisions)
    shown = page.view()["drafts"][0]
    with pytest.raises(Refused, match="isn't a request"):
        page.decide({"id": shown["id"], "sha256": shown["sha256"], "say": "send"} | change)
    assert not list(desk.decisions.iterdir())


def test_the_page_says_when_oracles_form_is_missing(desk, private):
    notice_draft(desk, private)
    assert "problem" not in Mail(desk.outbox, desk.decisions, private).view()["drafts"][0]
    (private / notice.BLANK).unlink()
    for folder in (private, None):
        assert "problem" in Mail(desk.outbox, desk.decisions, folder).view()["drafts"][0]


# --- the notice's dates and details ------------------------------------------------------------

@pytest.mark.parametrize("start", ["2027-02-02", "2028-01-17"])  # a Tuesday, and a year with no bank holidays listed
def test_a_start_the_notice_cannot_promise_is_refused(start):
    with pytest.raises(ValueError, match="Monday, no later than"):
        notice.check_start(start, date(2027, 1, 4))


def test_the_form_gives_the_same_week_as_the_words():
    values = notice.fields(YOU, "2027-01-18", "today")
    assert values["20"].startswith("Monday 18 January 2027") and values["21"].startswith("Friday 22 January 2027")


@pytest.mark.parametrize("found", [[*YOU], {"first_name": "Pat"}, YOU | {"city": 1}, YOU | {"extra": "x"}])
def test_details_in_another_form_are_not_used(tmp_path, found):
    (tmp_path / notice.DETAILS).write_text(json.dumps(found))
    with pytest.raises(ValueError, match="expected form"):
        notice.read_details(tmp_path)


def test_only_the_notices_fingerprint_covers_your_details(desk, private):
    text, plain = notice_draft(desk, private), raw()
    assert notice.fingerprint(plain, private) == notice.fingerprint(plain, None)
    assert notice.fingerprint(text, private) != notice.fingerprint(text, None)
