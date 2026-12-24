"""The nightly Parquet copy for the reporting database, and the script that sets it up (B111, B112, B144)."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest
from test_mac_ansible import VARS, _plist

from agent_platform.backup import nightly
from agent_platform.journal import Journal
from agent_platform.reporting import check, export
from agent_platform.secrets import fetch

ROOT = Path(__file__).resolve().parent.parent
ACTOR = "spiffe://platform/system/model-eval"
NOW = datetime(2026, 12, 23, 4, 15, tzinfo=UTC)


@pytest.fixture(autouse=True)
def keep_umask():
    before = os.umask(0o022)
    yield
    os.umask(before)


@pytest.fixture
def journal(tmp_path):
    path = tmp_path / "live" / "journal.db"
    path.parent.mkdir()
    with Journal(path) as j:
        j.append(ACTOR, "model.scored", {"score": 0.5, "note": "café £30\nnext line"})
        j.append(ACTOR, "model.scored", {"text": "x" * 40_000})
    return path


class FakeOci:
    def __init__(self, tmp_path):
        self.sent: dict[str, Path] = {}
        self.keep, self.down = tmp_path, False

    def __call__(self, cmd):
        assert cmd[1:4] == ["os", "object", "put"], "the Mac can only add to the feed"
        opt = {cmd[i]: cmd[i + 1] for i in range(4, len(cmd) - 1) if cmd[i].startswith("--")}
        assert opt["--bucket-name"] == "platform-reporting-feed" and "--no-overwrite" in cmd
        if self.down:
            return nightly.Proc(1, b"", b'ServiceError: {"status": 503}')
        self.sent[opt["--name"]] = Path(shutil.copy(opt["--file"], self.keep / "sent.parquet"))
        return nightly.Proc(0, b"", b"")


def send(oci, journal, tmp_path) -> str:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    bucket = nightly.Bucket(Path("/oci"), Path("/cfg"), runner=oci, bucket=export.BUCKET)
    return export.run(journal, bucket, scratch, NOW)


def test_the_copy_holds_every_event_and_its_name_says_so(journal, tmp_path):
    oci = FakeOci(tmp_path)
    name = send(oci, journal, tmp_path)
    assert name == "journal/20261223T041500Z-rows2-seq2.parquet"
    rows = duckdb.read_parquet(str(oci.sent[name])).fetchall()
    with Journal(journal) as j:
        first, second = j.events()
    assert rows[0] == (1, first.at, ACTOR, "model.scored", export.payload_text(first.payload), first.prev_hash, first.hash)
    assert json.loads(rows[0][4]) == first.payload
    # Too long for the database's text column: marked, never silently cut.
    assert json.loads(rows[1][4]) == {"_too_long_for_reporting_bytes": 40_011}
    assert rows[1][6] == second.hash


def test_an_empty_journal_still_sends_a_readable_file(tmp_path):
    path = tmp_path / "journal.db"
    Journal(path).close()
    oci = FakeOci(tmp_path)
    name = send(oci, path, tmp_path)
    assert name.endswith("-rows0-seq0.parquet")
    assert duckdb.read_parquet(str(oci.sent[name])).columns == list(export.COLUMNS)


def test_a_missing_journal_is_not_created(tmp_path):
    with pytest.raises(export.ExportError, match="no journal"):
        send(FakeOci(tmp_path), tmp_path / "gone.db", tmp_path)
    assert not (tmp_path / "gone.db").exists()


@pytest.mark.parametrize("down", [False, True])
def test_a_failed_upload_claims_no_success(journal, tmp_path, monkeypatch, capsys, down):
    oci = FakeOci(tmp_path)
    oci.down = down
    monkeypatch.setattr(export, "Bucket", lambda *a, **k: nightly.Bucket(*a, runner=oci, **k))
    metrics = tmp_path / "metrics"
    code = export.main(["--journal", str(journal), "--textfile-dir", str(metrics)])
    prom = metrics / "reporting_push.prom"
    assert (code, prom.exists()) == ((1, False) if down else (0, True))
    if not down:
        assert "platform_reporting_push_last_success_timestamp_seconds" in prom.read_text()
    else:
        assert "HTTP 503" in capsys.readouterr().err


def test_the_mac_job_runs_nightly_after_the_backup():
    plist = _plist("reporting", "reporting-export.plist.j2")
    backup = _plist("backup", "backup.plist.j2")
    assert plist["UserName"] == VARS["platform_user"]
    assert plist["WorkingDirectory"].startswith(VARS["deploy_root"])
    assert plist["StartCalendarInterval"] == {"Hour": 4, "Minute": 15} and plist["RunAtLoad"] is True
    assert tuple(plist["StartCalendarInterval"].values()) > tuple(backup["StartCalendarInterval"].values())
    args = plist["ProgramArguments"]
    assert args[0] == f"{VARS['deploy_root']}/venv/bin/python", "DuckDB is only in the locked runtime"
    assert args[args.index("-m") + 1] == "agent_platform.reporting.export"


def test_the_loader_checks_before_it_keeps_anything():
    sql = (ROOT / "infra" / "oci" / "reporting" / "setup.sql").read_text()
    body = sql.split("PROCEDURE reporting.load_journal", 1)[1].split("\n/\n", 1)[0]
    keep = body.index("INSERT INTO reporting.journal_events")
    assert body.index("-20001") < keep and body.index("-20002") < keep
    assert body.count("COMMIT") == 1 and body.index("COMMIT") > keep
    # Nothing in the database sends data out, and the owner of the copy can't sign in.
    for out in ("PUT_OBJECT", "EXPORT_DATA", "DELETE_OBJECT", "UTL_HTTP", "SEND_REQUEST"):
        assert out not in sql.upper(), out
    assert "reporting NO AUTHENTICATION" in sql
    # The names the Mac writes are the names the loader looks for.
    pattern = re.search(r"REGEXP_SUBSTR\(object_name, '([^']+)'", body).group(1)
    assert re.search(pattern, "journal/20261223T041500Z-rows2-seq2.parquet")


HOST = "abc-platformrpt.adb.uk-london-1.oraclecloudapps.com"
READER_PASSWORD = "Rb1" + "a" * 26
READY = {"items": [{"statementId": 1, "resultSet": {"items": [{"status": "ready"}]}}]}
# Records what reached it by argument and by pipe, then gives the next line of the answers file.
CURL = """#!/usr/bin/env python3
import json, os, sys
args, path = sys.argv[1:], os.environ["LOG"]
data = open(args[args.index("--data-binary") + 1].removeprefix("@")).read()
sent = sum('"curl"' in line for line in open(path))
with open(path, "a") as log:
    log.write(json.dumps({"tool": "curl", "args": args, "config": sys.stdin.read(), "data": data}) + "\\n")
answers = open(os.environ["ANSWERS"]).read().splitlines()
answer = answers[min(sent, len(answers) - 1)]
print(answer)
sys.exit(22 if answer.startswith("<") else 0)
"""
# Stands in for Vault: keeps the last secret written, and gives it back.
OCI = """#!/usr/bin/env python3
import json, os, sys
args, store = sys.argv[1:], os.environ["LOG"] + ".vault"
with open(os.environ["LOG"], "a") as log:
    log.write(json.dumps({"tool": "oci", "args": args}) + "\\n")
if "file:///dev/stdin" in args:
    open(store, "w").write(json.load(sys.stdin)["secretContentContent"])
elif "get-secret-bundle-by-name" in args:
    asked = sum("get-secret-bundle-by-name" in line for line in open(os.environ["LOG"]))
    if asked <= int(os.environ["VAULT_SLOW"]):
        sys.exit("NotAuthorizedOrNotFound")
    print(open(store).read())
elif "key" in args and "list" in args:
    print("key-id")
elif "list" not in args:
    print("mynamespace")
"""


def reader_secret() -> bytes:
    return base64.b64encode(json.dumps({"host": HOST, "password": READER_PASSWORD}).encode())


def reporting_db(tmp_path, command, answers, typed="", vault_slow=0):
    for name, body in {"tofu": f"#!/bin/sh\necho https://{HOST}/ords/apex\n", "oci": OCI, "curl": CURL}.items():
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    log, lines = tmp_path / "log", tmp_path / "answers"
    log.write_text("")
    lines.write_text("\n".join(a if isinstance(a, str) else json.dumps(a) for a in answers))
    env = os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "LOG": str(log), "ANSWERS": str(lines),
                        "VAULT_SLOW": str(vault_slow), "VAULT_RETRY_SECONDS": "0"}
    done = subprocess.run(["bash", str(ROOT / "scripts" / "reporting-db.sh"), command], check=False, text=True,
                          input=typed, capture_output=True, env=env)
    return done, [json.loads(line) for line in log.read_text().splitlines()]


def refused(code):
    return {"items": [{"statementId": 1, "errorCode": code, "errorDetails": f"{code:05d}. 00000 - refused"}]}


needs_jq = pytest.mark.skipif(not shutil.which("jq"), reason="jq not installed")


@needs_jq
@pytest.mark.parametrize("answer, code", [
    ({"items": [{"statementId": 1}, *READY["items"]]}, 0),
    ({"items": [{"statementId": 1, "errorCode": 942, "errorDetails": "ORA-00942"}, *READY["items"]]}, 1),
    ({"items": [{"statementId": 1, "resultSet": {"items": [{"status": "not ready"}]}}]}, 1),
    ({"items": []}, 1),
])
def test_the_setup_script_only_passes_on_a_ready_answer(tmp_path, answer, code):
    done, calls = reporting_db(tmp_path, "setup", [answer], 'pa"ss\\word\n')
    assert done.returncode == code, done.stdout + done.stderr
    (sent,) = [c for c in calls if c["tool"] == "curl"]
    assert not any("word" in a for a in sent["args"]), "the password only travels on a pipe"
    assert "ss\\word" not in done.stdout + done.stderr
    assert sent["config"].strip() == 'user = "ADMIN:pa\\"ss\\\\word"'
    assert "/n/mynamespace/b/platform-reporting-feed/o/journal/" in sent["data"]
    assert "__FEED_URI__" not in sent["data"]
    assert "http://watchman:3129" in sent["args"]


@needs_jq
def test_the_setup_script_shows_why_oracle_refused(tmp_path):
    page = "<html><style>p {}</style><p>IP Address Rejected</p></html>"
    done, _ = reporting_db(tmp_path, "load", [page], "secret-password\n")
    assert done.returncode == 1
    assert "IP Address Rejected" in done.stderr and "<" not in done.stderr and "p {}" not in done.stderr
    assert "secret-password" not in done.stdout + done.stderr


@needs_jq
def test_prices_views_and_sweeps_go_in_one_signed_in_request(tmp_path):
    done, calls = reporting_db(tmp_path, "prices", [READY], "admin-password\n")
    assert done.returncode == 0, done.stderr
    [sent] = [c["data"] for c in calls if c["tool"] == "curl"]
    order = [sent.index(x) for x in ("PROCEDURE reporting.load_prices", "VIEW reporting.database_use",
                                     "PACKAGE BODY reporting.sweeps", "VIEW reporting.sweep_status",
                                     "'REPORTING.SWEEP_'")]
    assert order == sorted(order) and not re.search(r"__[A-Z_]+__", sent)
    assert "/b/platform-reporting-feed/o/questions/'" in sent and "/b/platform-reporting-feed/o/prices/'" in sent


# --- the read-only login (B144) ------------------------------------------------------

def test_the_reader_sees_views_only_and_can_change_nothing():
    folder = ROOT / "infra" / "oci" / "reporting"
    sql = (folder / "reader.sql").read_text() + (folder / "views.sql").read_text()
    grants = re.findall(r"^GRANT (.+) TO reporting_reader;", sql, re.MULTILINE)
    assert grants == ["CREATE SESSION", "READ ON reporting.load_status", "READ ON reporting.database_use"]
    for name in ("load_status", "database_use"):
        assert f"CREATE OR REPLACE VIEW reporting.{name} AS" in sql
    assert "ALTER USER reporting_reader READ ONLY;" in sql


@needs_jq
def test_the_reader_gets_a_password_nobody_sees_and_is_proved_read_only(tmp_path):
    refusals = [refused(c) for c in (942, 41900, 942, 28194, 201)]
    done, calls = reporting_db(tmp_path, "reader", [READY, READY, READY, *refusals], "admin-password\n",
                               vault_slow=2)  # Vault can't give back a secret it was handed a moment ago
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("PASS  refused:") == 5
    sent = [c for c in calls if c["tool"] == "curl"]
    password = re.search(r'IDENTIFIED BY "(\w+)"', sent[0]["data"]).group(1)
    assert check.PASSWORD.fullmatch(password)
    assert password not in done.stdout + done.stderr + json.dumps([c["args"] for c in calls])
    # ADMIN only creates it. Everything after that signs in as the reader, from Vault.
    assert "ADMIN:" in sent[0]["config"]
    assert {c["config"].strip() for c in sent[1:]} == {f'user = "REPORTING_READER:{password}"'}


@needs_jq
@pytest.mark.parametrize("answers", [
    [READY],                        # a forbidden statement worked
    [READY, READY, refused(3113)],  # it failed, but not because it was refused
])
def test_a_reader_that_can_do_more_than_read_fails_the_check(tmp_path, answers):
    (tmp_path / "log.vault").write_bytes(reader_secret())
    done, _ = reporting_db(tmp_path, "check", answers)
    assert done.returncode == 1 and "FAIL  not refused" in done.stderr


@needs_jq
def test_a_secret_that_never_appears_fails_the_check(tmp_path):
    done, calls = reporting_db(tmp_path, "check", [READY], vault_slow=99)
    assert done.returncode == 1 and "can't read reporting-db-reader" in done.stderr
    assert not [c for c in calls if c["tool"] == "curl"]


def test_the_check_records_the_load_and_how_busy_the_database_is(tmp_path, capsys):
    paths = ("oci_config", "oci_bin", "appliance_dir", "agents_dir", "registry", "monitoring_dir")
    settings, out = tmp_path / "settings.json", tmp_path / "metrics"
    settings.write_text(json.dumps({
        "vault_id": "ocid" + "1.vault.oc1.uk-london-1." + "b" * 13 + "." + "a" * 60,
        "region": "uk-london-1"} | {p: f"/{p}" for p in paths}))
    bundle = json.dumps({"data": {"secret-bundle-content": {
        "content-type": "BASE64", "content": reader_secret().decode()}}}).encode()

    def result(row):
        return {"resultSet": {"items": [row]}}

    load = result({"status": "ready", "events": 2, "loaded_at_epoch": 1797965225})
    use = result({"cpu_seconds": 24.59, "cpus": 2, "storage_bytes": 718602240})
    sweeps = result({"pieces_left": 707, "passing": 0, "variants_tried": 12, "last_result_epoch": 1797965000})
    (no,) = refused(942)["items"]

    def go(items, vault_exit=0):
        for old in out.glob("*.prom"):
            old.unlink()
        asked = []
        code = check.main(["--settings", str(settings), "--textfile-dir", str(out)],
                          runner=lambda cmd: fetch.Proc(vault_exit, bundle, b""),
                          asker=lambda *login: asked.append(login) or json.dumps({"items": items}).encode())
        return code, asked, sorted(p.name for p in out.glob("*.prom"))

    assert go([load, use], vault_exit=1) == (1, [], []), "no secret, so the database is never asked"
    for bad in ([], [load, use], [no] * 3, [result({})] * 3):
        assert go(bad)[::2] == (1, [])
    # Each stands alone: one that fails says so and doesn't hide the other.
    assert go([load, no, no])[::2] == (1, ["reporting_load.prom"])
    assert go([result({"status": "not ready"}), use, sweeps])[::2] == (1, ["reporting_sweeps.prom", "reporting_use.prom"])
    assert go([load, use, sweeps]) == (
        0, [(HOST, READER_PASSWORD)], ["reporting_load.prom", "reporting_sweeps.prom", "reporting_use.prom"])
    assert "platform_sweeps_pieces_left 707" in (out / "reporting_sweeps.prom").read_text()
    assert "platform_reporting_load_timestamp_seconds 1797965225" in (out / "reporting_load.prom").read_text()
    assert "platform_reporting_cpu_seconds 24.59" in (out / "reporting_use.prom").read_text()
    seen = capsys.readouterr()
    assert READER_PASSWORD not in seen.out + seen.err


@pytest.mark.parametrize("value", [
    b"{}", b"[]", b"not json", b'{"host": "example.com", "password": "Rb1aaaaaaaaaaaaaaaa"}',
    b'{"host": "a.oraclecloudapps.com", "password": "short"}',
])
def test_the_password_only_goes_to_oracle(value):
    with pytest.raises(check.CheckError):
        check.login(value)


def test_the_mac_reads_the_database_every_5_minutes():
    plist = _plist("reporting", "reporting-check.plist.j2")
    assert plist["UserName"] == VARS["platform_user"] and plist["StartInterval"] == 300
    args = plist["ProgramArguments"]
    assert args[args.index("-m") + 1] == "agent_platform.reporting.check"
