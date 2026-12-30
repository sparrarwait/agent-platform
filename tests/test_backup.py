"""Nightly backups restore, notice a replaced journal and never claim a false success (B132)."""

from __future__ import annotations

import gzip
import json
import os
import tarfile
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_platform.backup import nightly
from agent_platform.journal import Journal

ACTOR = "spiffe://platform/system/model-eval"
NOW = datetime(2026, 12, 23, 3, 30, tzinfo=UTC)


class FakeOci:
    """Stands in for the OCI CLI: a write-once bucket kept in memory."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.calls: list[list[str]] = []
        self.corrupt_reads_of: str | None = None
        self.down = False

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        if self.down:
            return nightly.Proc(1, b"", b'ServiceError: {"status": 503}')
        verb = cmd[3]
        opt = {cmd[i]: cmd[i + 1] for i in range(4, len(cmd) - 1) if cmd[i].startswith("--")}
        assert opt["--bucket-name"] == "platform-backups"
        if verb == "list":
            names = [n for n in self.objects if n.startswith(opt["--prefix"])]
            # As the real CLI answers: no "data" at all when nothing matches.
            answer = {"prefixes": []} | ({"data": [{"name": n} for n in names]} if names else {})
            return nightly.Proc(0, json.dumps(answer).encode(), b"")
        if verb == "put":
            assert "--no-overwrite" in cmd
            assert opt["--name"] not in self.objects, "the Mac may not overwrite a copy"
            self.objects[opt["--name"]] = Path(opt["--file"]).read_bytes()
            return nightly.Proc(0, b"", b"")
        if verb == "get":
            data = self.objects[opt["--name"]]
            if self.corrupt_reads_of and opt["--name"].startswith(self.corrupt_reads_of):
                data = data[:-1] + bytes([data[-1] ^ 1])
            Path(opt["--file"]).write_bytes(data)
            return nightly.Proc(0, b"", b"")
        raise AssertionError(f"the backup never needs `object {verb}`")


@pytest.fixture(autouse=True)
def keep_umask():
    before = os.umask(0o022)
    yield
    os.umask(before)


@pytest.fixture
def oci():
    return FakeOci()


@pytest.fixture
def journal(tmp_path):
    path = tmp_path / "live" / "journal.db"
    path.parent.mkdir()
    add(path, 3)
    return path


def add(path: Path, count: int) -> None:
    with Journal(path) as j:
        for i in range(count):
            j.append(ACTOR, "model.scored", {"i": i})


def bucket(oci: FakeOci) -> nightly.Bucket:
    return nightly.Bucket(Path("/opt/homebrew/bin/oci"), Path("/cfg"), runner=oci)


def backup(oci, journal, tmp_path, now=NOW, settings=()) -> str:
    scratch = tmp_path / f"scratch-{len(oci.calls)}"
    scratch.mkdir()
    return nightly.run(journal, list(settings), bucket(oci), scratch, now)


def test_a_copy_restores_with_its_chain_intact(oci, journal, tmp_path):
    settings = tmp_path / "localhost.yml"
    settings.write_text("oci_vault_id: x\n")
    name = backup(oci, journal, tmp_path, settings=[settings])
    assert name == "journal/2026/12/23/20261223T033000Z-seq3.db.gz"
    assert oci.objects["settings/2026/12/23/20261223T033000Z/localhost.yml"] == settings.read_bytes()

    archive = tmp_path / "fetched.gz"
    archive.write_bytes(oci.objects[name])
    got = nightly.restore(archive, tmp_path / "restored.db")
    with Journal(journal) as live:
        assert (got.events, (got.seq, got.hash)) == (3, live.head())


def test_a_file_made_later_joins_once_it_is_there(oci, journal, tmp_path, monkeypatch, capsys):
    ours = bucket(oci)
    monkeypatch.setattr(nightly, "Bucket", lambda *a: ours)
    roadmap = tmp_path / "roadmap.json"
    run = ["run", "--journal", str(journal), "--textfile-dir", str(tmp_path), "--if-there", str(roadmap)]
    assert nightly.main(run) == 0
    assert "roadmap.json isn't there yet" in capsys.readouterr().out
    roadmap.write_text("{}")
    oci.objects.clear()  # both runs are in the same second, and a copy can't be replaced
    assert nightly.main(run) == 0
    assert any(name.endswith("/roadmap.json") for name in oci.objects)


def test_the_price_history_is_copied_once_a_week(oci, tmp_path):
    folder = tmp_path / "tiingo"
    (folder / "revised").mkdir(parents=True)
    (folder / "ABC.csv.gz").write_bytes(b"prices")
    (folder / "revised" / "ABC.csv.gz").write_bytes(b"older prices")
    (folder / "XYZ.tmp").write_bytes(b"half")

    def copy(days: int):
        scratch = tmp_path / f"day-{days}"
        scratch.mkdir()
        return nightly.backup_prices(folder, bucket(oci), scratch, NOW + timedelta(days=days))

    first = copy(0)
    assert first.startswith("prices/") and copy(6) is None
    assert copy(7) is not None and len(oci.objects) == 2
    (tmp_path / "got.tar").write_bytes(oci.objects[first])
    with tarfile.open(tmp_path / "got.tar") as tar:
        names = sorted(member.name for member in tar.getmembers() if member.isfile())
    assert names == ["tiingo/ABC.csv.gz", "tiingo/revised/ABC.csv.gz"]


def test_no_price_history_yet_is_not_a_failure(oci, tmp_path):
    assert nightly.backup_prices(tmp_path / "none", bucket(oci), tmp_path, NOW) is None
    assert not oci.calls


def test_the_next_night_adds_a_new_copy(oci, journal, tmp_path):
    first = backup(oci, journal, tmp_path)
    add(journal, 2)
    second = backup(oci, journal, tmp_path, NOW + timedelta(days=1))
    assert bucket(oci).journal_copies() == [first, second]


@pytest.mark.parametrize("events", [1, 5])
def test_a_replaced_journal_is_refused(oci, journal, tmp_path, events):
    """A shorter or longer journal with a valid chain of its own is still not ours."""
    backup(oci, journal, tmp_path)
    for file in journal.parent.iterdir():
        file.unlink()
    add(journal, events)
    held = dict(oci.objects)
    with pytest.raises(nightly.BackupError, match="no longer contains event 3"):
        backup(oci, journal, tmp_path, NOW + timedelta(days=1))
    assert oci.objects == held


def test_a_tampered_journal_is_never_uploaded(oci, journal, tmp_path):
    db = sqlite3.connect(journal)
    db.execute("DROP TRIGGER events_no_update")
    db.execute("UPDATE events SET payload = '{}' WHERE seq = 2")
    db.commit()
    db.close()
    with pytest.raises(nightly.BackupError, match="does not restore"):
        backup(oci, journal, tmp_path)
    assert not oci.objects


def test_a_damaged_previous_copy_is_reported(oci, journal, tmp_path):
    name = backup(oci, journal, tmp_path)
    oci.objects[name] = oci.objects[name][:100]
    with pytest.raises(nightly.BackupError, match="does not restore"):
        backup(oci, journal, tmp_path, NOW + timedelta(days=1))


def test_a_copy_that_reads_back_differently_fails(oci, journal, tmp_path):
    oci.corrupt_reads_of = "journal/"
    with pytest.raises(nightly.BackupError, match="reads back differently"):
        backup(oci, journal, tmp_path)


def test_a_missing_journal_fails_rather_than_starting_a_new_one(oci, tmp_path):
    with pytest.raises(nightly.BackupError, match="no journal"):
        backup(oci, tmp_path / "gone.db", tmp_path)
    assert not (tmp_path / "gone.db").exists()


@pytest.mark.parametrize("answer", [b"", b"{}", b"[]", b"null", b'{"data": null, "prefixes": []}'])
def test_an_answer_it_cannot_read_is_not_an_empty_bucket(answer):
    odd = nightly.Bucket(Path("/oci"), Path("/cfg"), runner=lambda cmd: nightly.Proc(0, answer, b""))
    with pytest.raises(nightly.BackupError, match="unexpected answer"):
        odd.journal_copies()


def test_restore_refuses_to_overwrite(journal, tmp_path):
    archive = tmp_path / "a.gz"
    with journal.open("rb") as src, gzip.open(archive, "wb") as dst:
        shutil.copyfileobj(src, dst)
    with pytest.raises(nightly.BackupError, match="already exists"):
        nightly.restore(archive, journal)


def test_command_line_backs_up_records_success_and_restores(oci, journal, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(nightly.Bucket, "_oci", _through(oci))
    metrics = tmp_path / "metrics"
    run = ["run", "--journal", str(journal), "--textfile-dir", str(metrics)]
    assert nightly.main(run) == 0
    assert "platform_backup_last_success_timestamp_seconds" in (metrics / "backup_success.prom").read_text()
    out = tmp_path / "restored.db"
    assert nightly.main(["--auth", "security_token", "--profile", "p", "restore", "--out", str(out)]) == 0
    assert "PASS  restored journal/" in capsys.readouterr().out
    with Journal(out) as j:
        assert j.verify() == 3


def test_a_failed_run_records_the_attempt_but_no_success(oci, journal, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(nightly.Bucket, "_oci", _through(oci))
    oci.down = True
    metrics = tmp_path / "metrics"
    assert nightly.main(["run", "--journal", str(journal), "--textfile-dir", str(metrics)]) == 1
    assert (metrics / "backup_attempt.prom").exists() and not (metrics / "backup_success.prom").exists()
    assert "HTTP 503" in capsys.readouterr().err


def _through(oci):
    original = nightly.Bucket._oci

    def call(self, *args):
        return original(nightly.Bucket(self.oci_bin, self.config, self.profile, self.auth, oci), *args)

    return call
