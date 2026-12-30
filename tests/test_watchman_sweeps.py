"""The strategy sweeps on the watchman (decision B401)."""

from __future__ import annotations

import json
from dataclasses import astuple
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pytest

from agent_platform.host import watchman_sweeps as sweeps
from agent_platform.investment import backtest
from agent_platform.reporting import questions

PRICES = "prices/20261230T050000Z-rows1.parquet"
STEM = "20261230T050000Z-rows1"


@pytest.fixture(scope="module")
def parquet(tmp_path_factory) -> Path:
    """The matching check's made-up prices, as a price file starting a year before 2015."""
    out = tmp_path_factory.mktemp("prices") / "prices.parquet"
    first = date(2015, 1, 1) - timedelta(days=backtest.SAMPLE_START - 1)
    db = duckdb.connect()
    db.execute("CREATE TABLE p (ticker VARCHAR, day DATE, open DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, adj_close DOUBLE)")
    db.executemany("INSERT INTO p VALUES (?, ?, ?, ?, ?, ?, ?)", [
        ["SPY" if r.share == 0 else f"T{r.share:03}", first + timedelta(days=r.day - 1), r.open, r.low, r.close,
         r.volume, r.adj_close] for r in backtest.sample()])
    db.execute(f"COPY p TO '{out}' (FORMAT parquet)")
    return out


def arrive(folder: Path, parquet: Path, variants: list) -> None:
    (folder / "in").mkdir(parents=True)
    (folder / "in" / "prices").write_bytes(parquet.read_bytes())
    (folder / "in" / "prices.name").write_text(PRICES)
    (folder / "in" / "questions").write_text(json.dumps([{"id": "stop", "variants": variants}]))


def test_the_price_file_gives_the_same_answers_as_the_reference(tmp_path, parquet):
    found, start = sweeps.rows(parquet)
    prices = backtest.Prices(found, start)
    settings = backtest.SAMPLE_SETTINGS[1]
    assert start == backtest.SAMPLE_START
    reference = backtest.Prices(backtest.sample(), backtest.SAMPLE_START)
    assert backtest.History(prices, 1).test(settings) == backtest.History(reference, 1).test(settings)


def test_every_piece_is_tested_once_and_not_again_after_sending(tmp_path, parquet, monkeypatch):
    monkeypatch.setattr(sweeps, "SHUFFLES", 2)
    variants = [list(astuple(backtest.Settings())), list(astuple(backtest.Settings(stop=10)))]
    arrive(tmp_path, parquet, variants)
    assert sweeps.run(tmp_path, minutes=5) == 3
    zero = json.loads((tmp_path / "out" / STEM / "stop-0.json").read_text())
    assert len(zero["results"]) == 2 and len(zero["market"]) == 4 and zero["prices"] == f"{STEM}.parquet"
    sent = []

    def cli(*args):
        sent.append(args)
        return json.dumps({"data": []}) if args[1] == "list" else ""

    sweeps.sync(tmp_path, cli)
    assert sum(a[1] == "put" for a in sent) == 3
    sweeps.sync(tmp_path, cli)
    assert sum(a[1] == "put" for a in sent) == 3, "nothing is sent twice"
    assert sweeps.run(tmp_path, minutes=5) == 0


def test_nothing_runs_before_anything_has_arrived(tmp_path):
    assert sweeps.run(tmp_path, minutes=1) == 0


def test_sync_takes_only_the_newest_well_named_files(tmp_path):
    held = ["prices/20261201T000000Z-rows5.parquet", PRICES, "prices/zzz", "journal/20261230T000000Z.parquet"]
    fetched = []

    def cli(*args):
        if args[1] == "list":
            prefix = args[args.index("--prefix") + 1]
            return json.dumps({"data": [{"name": n} for n in held if n.startswith(prefix)]})
        fetched.append(args[args.index("--name") + 1])
        Path(args[args.index("--file") + 1]).write_text("x")
        return ""

    sweeps.sync(tmp_path, cli)
    assert fetched == [PRICES]
    assert (tmp_path / "in" / "prices.name").read_text() == PRICES


def test_it_takes_the_questions_as_the_mac_sends_them(tmp_path):
    body = questions.expand([{"id": "stop", "question": "How far away should the stop be?", "vary": {"stop": [10, 12]},
                              "changes_when": "Another stop scores higher without a deeper drawdown."}])
    assert all(len(v) == 10 for v in body[0]["variants"])
