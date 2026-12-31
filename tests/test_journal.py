"""The journal is append-only, attributed and tamper-evident (B39)."""

from __future__ import annotations

import sqlite3
import threading

import pytest

from agent_platform.journal import GENESIS, Journal, JournalError

NEWS = "spiffe://platform/agent/news"
EXEC = "spiffe://platform/agent/execution"


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "journal.db") as j:
        yield j


def test_append_and_read_back(journal):
    first = journal.append(NEWS, "news.digest", {"items": 3})
    second = journal.append(EXEC, "trade.proposed", {"ticker": "VWRP", "qty": 1})
    assert first.prev_hash == GENESIS
    assert second.prev_hash == first.hash
    assert [e.kind for e in journal.events()] == ["news.digest", "trade.proposed"]
    assert journal.head() == (second.seq, second.hash)
    assert journal.verify() == 2


def test_filters(journal):
    journal.append(NEWS, "news.digest", {})
    e = journal.append(EXEC, "trade.proposed", {})
    assert [x.seq for x in journal.events(kind="trade.proposed")] == [e.seq]
    assert [x.seq for x in journal.events(since=1)] == [e.seq]


@pytest.mark.parametrize("sql", ["UPDATE events SET kind = 'x'", "DELETE FROM events"])
def test_history_cannot_be_rewritten_through_sqlite(journal, sql):
    journal.append(NEWS, "news.digest", {})
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        journal._db.execute(sql)


def _tamper(path, sql):
    """Change the file the way an attacker with file access would: drop the triggers first."""
    db = sqlite3.connect(path)
    db.executescript("DROP TRIGGER events_no_update; DROP TRIGGER events_no_delete;" + sql)
    db.commit()
    db.close()


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("UPDATE events SET payload = '{\"qty\":100}' WHERE seq = 2;", "does not match its hash"),
        ("DELETE FROM events WHERE seq = 2;", "chain broken"),
        ("UPDATE events SET seq = 0 WHERE seq = 1;", "out of order"),  # the number isn't in the hash
        ("UPDATE events SET actor = 'spiffe://platform/agent/news' WHERE seq = 3;", "does not match"),
    ],
)
def test_tampering_behind_sqlites_back_is_detected(tmp_path, sql, message):
    path = tmp_path / "journal.db"
    with Journal(path) as j:
        for i in range(3):
            j.append(EXEC, "trade.proposed", {"qty": i})
    _tamper(path, sql)
    with Journal(path) as j, pytest.raises(JournalError, match=message):
        j.verify()


@pytest.mark.parametrize(
    "actor",
    ["", "news", "spiffe://other/agent/news", "spiffe://platform/agent/News", "spiffe://platform/agent/a b"],
)
def test_unattributed_writes_are_refused(journal, actor):
    with pytest.raises(JournalError, match="actor"):
        journal.append(actor, "news.digest", {})


@pytest.mark.parametrize("kind", ["", "News", "news..digest", "news digest", "1news"])
def test_bad_kinds_are_refused(journal, kind):
    with pytest.raises(JournalError, match="kind"):
        journal.append(NEWS, kind, {})


@pytest.mark.parametrize("payload", [["list"], {"x": object()}, {"x": float("nan")}, {"x": {1, 2}}])
def test_bad_payloads_are_refused(journal, payload):
    with pytest.raises(JournalError, match="payload"):
        journal.append(NEWS, "news.digest", payload)
    assert journal.verify() == 0, "a refused write leaves nothing behind"


def test_payload_hash_is_independent_of_key_order(tmp_path):
    a = Journal(tmp_path / "a.db").append(NEWS, "x", {"a": 1, "b": 2}, at="t")
    b = Journal(tmp_path / "b.db").append(NEWS, "x", {"b": 2, "a": 1}, at="t")
    assert a.hash == b.hash


def test_concurrent_writers_keep_one_chain(tmp_path):
    path = tmp_path / "journal.db"
    Journal(path).close()

    def writer(n):
        with Journal(path) as j:
            for i in range(25):
                j.append(NEWS, "news.item", {"writer": n, "i": i})

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with Journal(path) as j:
        assert j.verify() == 100


def test_export_since_feeds_the_nightly_push(journal):
    journal.append(NEWS, "news.digest", {"n": 1})
    second = journal.append(NEWS, "news.digest", {"n": 2})
    rows = journal.export_since(1)
    assert [r["seq"] for r in rows] == [second.seq]
    assert set(rows[0]) == {"seq", "at", "actor", "kind", "payload", "prev_hash", "hash"}


def test_unknown_schema_version_is_refused(tmp_path):
    path = tmp_path / "journal.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(JournalError, match="schema version"):
        Journal(path)


def test_verify_command(tmp_path, capsys):
    from agent_platform import journal as mod

    path = tmp_path / "journal.db"
    with Journal(path) as j:
        j.append(NEWS, "news.digest", {})
    assert mod.main(["verify", str(path)]) == 0
    assert "1 events" in capsys.readouterr().out
    _tamper(path, "UPDATE events SET kind = 'x.y' WHERE seq = 1;")
    assert mod.main(["verify", str(path)]) == 1
    assert mod.main(["verify", str(tmp_path / "missing.db")]) == 1


def test_snapshot_is_a_consistent_rollback_journal_copy(tmp_path):
    import sqlite3

    from agent_platform.journal import Journal, snapshot

    live = tmp_path / "journal" / "journal.db"
    live.parent.mkdir()
    with Journal(live) as journal:
        journal.append("spiffe://platform/system/test", "test.one", {"n": 1})
        journal.append("spiffe://platform/system/test", "test.two", {"n": 2})
        out = tmp_path / "journal-snapshot" / "journal.db"
        assert snapshot(live, out) == 2  # while the writer is still open
    copy = sqlite3.connect(out)
    assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert copy.execute("SELECT count(*) FROM events").fetchone()[0] == 2
    copy.close()
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert not any(p.name.startswith(".tmp-") for p in out.parent.iterdir())
