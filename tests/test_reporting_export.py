"""The nightly Parquet copy for the reporting database, and the script that sets it up (B111, B112)."""

from __future__ import annotations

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
from agent_platform.reporting import export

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


@pytest.mark.skipif(not shutil.which("jq"), reason="jq not installed")
@pytest.mark.parametrize("answer, code", [
    ({"items": [{"statementId": 1}, {"statementId": 2, "resultSet": {"items": [{"status": "ready"}]}}]}, 0),
    ({"items": [{"statementId": 1, "errorCode": 942, "errorDetails": "ORA-00942"},
                {"statementId": 2, "resultSet": {"items": [{"status": "ready"}]}}]}, 1),
    ({"items": [{"statementId": 1, "resultSet": {"items": [{"status": "not ready"}]}}]}, 1),
    ({"items": []}, 1),
])
def test_the_setup_script_only_passes_on_a_ready_answer(tmp_path, answer, code):
    stubs = {
        "tofu": "echo https://abc-platformrpt.adb.uk-london-1.oraclecloudapps.com/ords/apex",
        "oci": "echo mynamespace",
        "curl": f"printf '%s\\n' \"$@\" > {tmp_path}/args; cat > {tmp_path}/stdin; cat {tmp_path}/answer",
    }
    for name, line in stubs.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{line}\n")
        (tmp_path / name).chmod(0o755)
    (tmp_path / "answer").write_text(json.dumps(answer))
    done = subprocess.run(["bash", str(ROOT / "scripts" / "reporting-db.sh"), "setup"], check=False, text=True,
                          input='pa"ss\\word\n', capture_output=True,
                          env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert done.returncode == code, done.stdout + done.stderr
    args = (tmp_path / "args").read_text()
    assert "ss\\word" not in args + done.stdout + done.stderr, "the password only travels on standard input"
    assert (tmp_path / "stdin").read_text().strip() == 'user = "ADMIN:pa\\"ss\\\\word"'
    assert "/n/mynamespace/b/platform-reporting-feed/o/journal/" in args and "__FEED_URI__" not in args
    assert "http://watchman:3129" in args


def test_the_setup_script_shows_why_oracle_refused(tmp_path):
    for name, line in {
        "tofu": "echo https://abc-platformrpt.adb.uk-london-1.oraclecloudapps.com/ords/apex",
        "oci": "echo mynamespace",
        "curl": "cat > /dev/null; printf '<html><style>p {}</style>\\n<p>IP Address Rejected</p></html>'; exit 22",
    }.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{line}\n")
        (tmp_path / name).chmod(0o755)
    done = subprocess.run(["bash", str(ROOT / "scripts" / "reporting-db.sh"), "load"], check=False, text=True,
                          input="secret-password\n", capture_output=True,
                          env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert done.returncode == 1
    assert "IP Address Rejected" in done.stderr and "<" not in done.stderr and "p {}" not in done.stderr
    assert "secret-password" not in done.stdout + done.stderr
