"""Share prices for the strategy sweeps (B146)."""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from test_mac_ansible import VARS, _plist

from agent_platform.reporting import prices

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
KEY = "k" * 40


def listing(rows):
    text = io.StringIO()
    out = csv.writer(text)
    out.writerow(["ticker", "exchange", "assetType", "priceCurrency", "startDate", "endDate"])
    out.writerows(rows)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("supported_tickers.csv", text.getvalue())
    return data.getvalue()


def name(n):
    return "".join(chr(65 + n // 26**p % 26) for p in (2, 1, 0))


# Every third company failed.
LISTED = [[name(n), "NYSE", "Stock", "USD", "2001-01-02", "2017-05-01" if n % 3 == 0 else "2026-12-22"]
          for n in range(900)]


def answer(close=10.0, days=("2026-12-21", "2026-12-22")):
    return json.dumps([{
        "date": f"{d}T00:00:00.000Z", "open": 9, "high": 11, "low": 8, "close": close, "volume": 100,
        "adjOpen": 9, "adjHigh": 11, "adjLow": 8, "adjClose": close, "adjVolume": 100, "divCash": 0.0,
        "splitFactor": 1.0} for d in days]).encode()


class Tiingo:
    def __init__(self, close=10.0, limit=10**6, bad=()):
        self.calls, self.close, self.limit, self.bad = [], close, limit, bad

    def __call__(self, url, key):
        self.calls.append((url, key))
        if url == prices.LIST_URL:
            return listing(LISTED)
        if len(self.calls) > self.limit:
            raise prices.LimitReached("slow down")
        return answer(0.0 if url.split("/")[5] in self.bad else self.close)


class FakeBucket:
    def __init__(self, folder):
        self.folder, self.sent = folder, []

    def put(self, name, file):
        self.sent.append(name)
        (self.folder / "sent.parquet").write_bytes(file.read_bytes())


def go(tmp_path, tiingo, bucket, now=NOW):
    return prices.run(tmp_path / "tiingo", bucket, KEY, now, tiingo, pause=0)


def test_the_pick_is_repeatable_and_blind_to_failure():
    wrong = [
        ["ZZZA", "NYSE", "ETF", "USD", "2001-01-02", "2026-12-22"],
        ["ZZZB", "PINK", "Stock", "USD", "2001-01-02", "2026-12-22"],
        ["ZZZC", "NYSE", "Stock", "USD", "2001-01-02", "2014-12-31"],
        ["ZZZDW", "NASDAQ", "Stock", "USD", "2001-01-02", "2026-12-22"],
        ["ZZ-P", "NYSE", "Stock", "USD", "2001-01-02", "2026-12-22"],
        ["ZZZE", "NYSE", "Stock", "USD", "2001-01-02", "2016-12-22"],  # one ticker, two companies
        ["ZZZE", "NYSE", "Stock", "USD", "2019-01-02", "2026-12-22"],
    ]
    picked = prices.choose(listing(LISTED + wrong))
    assert picked == prices.choose(listing(wrong + LISTED[::-1])), "the order of the list doesn't matter"
    assert len(picked) == len(set(picked)) == prices.SHARES + 1 and picked[-1] == "SPY"
    assert not [t for t in picked if t.startswith("ZZ")]
    failed = {r[0] for r in LISTED if r[5] < "2026"}
    assert 0.25 < len(failed & set(picked)) / prices.SHARES < 0.42, "failed companies are in it, in proportion"
    with pytest.raises(prices.PriceError):
        prices.choose(listing(LISTED[:100]))


def test_a_run_stays_inside_the_free_plan_and_sends_only_a_full_set(tmp_path):
    assert prices.PER_RUN < 50 and prices.SHARES + 1 <= 500
    tiingo, bucket = Tiingo(), FakeBucket(tmp_path)
    assert go(tmp_path, tiingo, bucket) == (411, 0, [], None)
    assert len(tiingo.calls) == 1 + prices.PER_RUN
    # Told to slow down, it keeps what it has and carries on next time.
    assert go(tmp_path, Tiingo(limit=5), bucket) == (406, 0, [], None)
    runs = [go(tmp_path, tiingo, bucket) for _ in range(12)]
    assert [r[3] for r in runs[:10]] == [None] * 10 and bucket.sent == [runs[10][3]]
    assert re.fullmatch(r"prices/20261223T120000Z-rows902\.parquet", bucket.sent[0])
    assert runs[11] == (0, 0, [], None), "the same prices are never sent twice"
    held = duckdb.read_parquet(str(tmp_path / "sent.parquet"))
    assert held.columns == list(prices.COLUMNS)
    assert held.filter("ticker = 'SPY'").count("*").fetchall()[0][0] == 2


def test_a_changed_price_is_counted_and_the_old_file_kept(tmp_path):
    path = tmp_path / "ABC.csv.gz"
    assert prices.save(path, prices.parse("ABC", answer(10.0)), "20261223") == 0
    more = answer(10.0, ("2026-12-21", "2026-12-22", "2026-12-23"))
    assert prices.save(path, prices.parse("ABC", more), "20270120") == 0, "a new day is not a revision"
    assert prices.save(path, prices.parse("ABC", answer(12.5)), "20270217") == 3, "two changed, one gone"
    with gzip.open(tmp_path / "revised" / "ABC-20270217.csv.gz", "rt") as fh:
        assert [r["close"] for r in csv.DictReader(fh)] == ["10.0"] * 3


def test_one_bad_share_is_set_aside_and_the_rest_carry_on(tmp_path):
    chosen, bucket = prices.choose(listing(LISTED)), FakeBucket(tmp_path)
    bad = chosen[0]
    runs = [go(tmp_path, Tiingo(bad=[bad]), bucket) for _ in range(12)]
    assert runs[-1][:3] == (0, 0, [bad]) and len(bucket.sent) == 1 and "rows900" in bucket.sent[0]
    # Tried again a day later, and sent again now that it works.
    later = go(tmp_path, Tiingo(), bucket, NOW + timedelta(days=2))
    assert later[:3] == (0, 0, []) and "rows902" in bucket.sent[1]


@pytest.mark.parametrize("bad", [["SPY"], prices.choose(listing(LISTED))[:30]])
def test_nothing_is_sent_without_the_market_or_with_many_shares_missing(tmp_path, bad):
    bucket = FakeBucket(tmp_path)
    for _ in range(14):
        try:
            go(tmp_path, Tiingo(bad=bad), bucket)
        except prices.PriceError as exc:
            problem = str(exc)
    assert not bucket.sent and "can't be used" in problem


def test_histories_are_refreshed_after_four_weeks(tmp_path):
    bucket = FakeBucket(tmp_path)
    for _ in range(12):
        go(tmp_path, Tiingo(), bucket)
    assert go(tmp_path, Tiingo(), bucket, NOW + timedelta(days=27))[0] == 0
    assert go(tmp_path, Tiingo(), bucket, NOW + timedelta(days=29))[0] == 451 - prices.PER_RUN


@pytest.mark.parametrize("bad", [
    b"not json", b'{"detail": "Invalid token"}', b'[{"date": "2026-12-22"}]', answer(0.0),
    answer(days=("2026-12-22", "2026-12-21")), answer(days=("2026-12-22", "2026-12-22")),
])
def test_bad_answers_are_refused(bad):
    with pytest.raises(prices.BadShare):
        prices.parse("ABC", bad)


def test_the_key_is_only_ever_in_the_header(tmp_path):
    tiingo = Tiingo()
    go(tmp_path, tiingo, FakeBucket(tmp_path))
    assert not [url for url, _ in tiingo.calls if KEY in url]
    assert {key for url, key in tiingo.calls if url == prices.LIST_URL} == {None}
    assert not [p for p in (tmp_path / "tiingo").rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()]


def test_the_loader_replaces_all_or_nothing():
    sql = (ROOT / "infra" / "oci" / "reporting" / "prices.sql").read_text()
    body = sql.split("PROCEDURE reporting.load_prices", 1)[1].split("\n/\n", 1)[0]
    assert body.index("-20003") < body.index("DELETE FROM reporting.prices;") < body.index("COMMIT")
    pattern = re.search(r"REGEXP_SUBSTR\(object_name, '([^']+)'", body).group(1)
    assert re.search(pattern, "prices/20261223T120000Z-rows902.parquet")
    stage = re.search(r"prices_stage \((.+?)\n\);", sql, re.DOTALL).group(1)
    assert re.findall(r"(\w+) (?:VARCHAR2|DATE|BINARY_DOUBLE)", stage) == list(prices.COLUMNS)


def test_the_mac_fetches_prices_hourly():
    plist = _plist("reporting", "prices.plist.j2")
    assert plist["UserName"] == VARS["platform_user"] and plist["StartInterval"] == 3600
    assert "KeepAlive" not in plist and "RunAtLoad" not in plist, "a retry would spend the hour's requests twice"
    args = plist["ProgramArguments"]
    assert args[args.index("-m") + 1] == "agent_platform.reporting.prices"
    assert "/data/marketdata/" in args[args.index("--folder") + 1]
    assert args[args.index("--questions") + 1].endswith("/config/sweep-questions.json")
    assert args[args.index("--digest-file") + 1].endswith("/agents/news/prices/shares.json"), "what compose.yaml mounts"


def test_the_digest_gets_two_shares_closes_in_todays_shares(tmp_path):
    """B168. ServiceNow split 5 for 1 in December 2025, so older closes must be divided by five."""
    def day(when, close, split=1.0):
        row = json.loads(answer(close, (when,)))[0]
        return row | {"splitFactor": split}
    held = [day("2025-12-15", 500.0), day("2025-12-18", 100.0, 5.0), day("2025-12-31", 110.0), day("2026-12-14", 77.0),
            day("2026-12-16", 78.0), day("2026-12-21", 79.0)]
    assert prices.closes(prices.parse("NOW", json.dumps(held).encode())) == {
        "latest": {"day": "2026-12-21", "close": 79.0}, "week_before": {"day": "2026-12-14", "close": 77.0},
        "last_year": {"day": "2025-12-31", "close": 110.0}}
    assert prices.closes(prices.parse("NOW", json.dumps([held[0], held[1], *held[3:]]).encode()))["last_year"]["close"] == 100.0
    before = [held[0], *held[3:], day("2026-12-22", 16.0, 5.0)]
    assert prices.closes(prices.parse("NOW", json.dumps(before).encode()))["week_before"]["close"] == 15.4

    dest, asked = tmp_path / "news" / "prices" / "shares.json", []

    def tiingo(url, key):
        asked.append((url, key))
        return json.dumps(held).encode()
    assert prices.for_digest(dest, KEY, NOW, tiingo) is True
    assert set(json.loads(dest.read_text())["shares"]) == {"ORCL", "NOW"}
    assert all("startDate=2025-12-15" in url and KEY not in url for url, _ in asked)
    assert prices.for_digest(dest, KEY, NOW + timedelta(hours=1), tiingo) is False and len(asked) == 2
    with pytest.raises(prices.BadShare):
        prices.for_digest(dest, KEY, NOW + timedelta(days=1), lambda *_: b"[]")
    assert json.loads(dest.read_text())["shares"], "the old file stays"
    assert prices.PER_RUN + len(prices.DIGEST_SHARES) + 1 <= 50, "the free plan's requests in an hour"


def test_the_first_days_of_january_still_find_last_year(tmp_path):
    asked = []
    with pytest.raises(prices.BadShare):
        prices.for_digest(tmp_path / "x.json", KEY, datetime(2027, 1, 3, 7, tzinfo=UTC), lambda url, _: asked.append(url) or b"[]")
    assert "startDate=2025-12-15" in asked[0], "on 3 January the last close may be from 31 December"
