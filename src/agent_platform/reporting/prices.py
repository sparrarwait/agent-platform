"""Daily US share prices from Tiingo, for the strategy sweeps (decision B146).

The launch daemon runs this every hour as the platform account. It first sends the sweeps'
questions, if they have changed (B138), then:

1. On the first run, choose the shares once and keep the list: a fixed, repeatable pick from
   everything Tiingo has ever listed, companies that later failed included.
2. Fetch up to 40 of the histories that are missing or over four weeks old, which stays
   inside the free plan (50 requests an hour, 500 symbols a month).
   One share Tiingo answers badly for is set aside for a day; the rest carry on.
3. If a price we already held has changed, keep the old file beside the new one and count it.
4. When every other history is fresh, send them all to the reporting bucket as one Parquet file.

Once the paper portfolios are switched on, it spends the rest of the same allowance on each
share's newest days (daily_prices.py, B192).

Once a day it also leaves the latest closing prices of the shares in Chris's weekly digest in a
small file, which is all the news agent can see (B168).

The free plan is for personal use: the prices stay on the Mac and in our own private bucket
and database. The key is read from Vault for each run and never written to disk.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb

from agent_platform.backup.nightly import BackupError, Bucket
from agent_platform.host import textfile
from agent_platform.identity import registry
from agent_platform.reporting import questions
from agent_platform.reporting.export import BUCKET
from agent_platform.secrets import fetch

LIST_URL = "https://apimedia.tiingo.com/docs/tiingo/daily/supported_tickers.zip"
PRICES_URL = "https://api.tiingo.com/tiingo/daily/{ticker}/prices?startDate={start}"
KEY = re.compile(r"[A-Za-z0-9]{20,80}")
PREFIX = "prices/"
# Tiingo lists few failed companies that ended before 2015, so earlier tests would flatter any
# rule. Two years more than that, because the rules look back up to a year.
FIRST_DAY, LISTED_UNTIL = "2013-01-01", "2015-01-01"
SHARES = 450
MARKET = "SPY"  # the market itself, for the regime filter (S2)
PER_RUN = 40
MAX_AGE = 28 * 86400
RETRY_AFTER = 86400  # a share that was set aside
DIGEST_SHARES = ("ORCL", "NOW")  # shown in the weekly digest; the same list is in config/news.yaml
DIGEST_AGE = 20 * 3600
MAX_ASIDE = 20  # more than this is a problem with Tiingo or with us, not with a share or two
# Our name, then Tiingo's. Prices are as traded; adj_close also allows for splits and dividends.
FIELDS = {"open": "open", "high": "high", "low": "low", "close": "close", "volume": "volume",
          "div_cash": "divCash", "split_factor": "splitFactor", "adj_close": "adjClose"}
COLUMNS = {"ticker": "VARCHAR", "day": "DATE"} | dict.fromkeys(FIELDS, "DOUBLE")

Get = Callable[[str, str | None], bytes]


class PriceError(Exception):
    """Prices could not be fetched or are not usable. Never holds the key."""


class BadShare(PriceError):
    """One share's history can't be used. Says nothing about the others."""


class LimitReached(PriceError):
    """Tiingo said to slow down. The next run carries on."""


def get(url: str, key: str | None) -> bytes:
    request = urllib.request.Request(url, headers={"Authorization": f"Token {key}"} if key else {})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310 # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            return answer.read(100_000_000)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise LimitReached("Tiingo's request limit is reached") from None
        if exc.code == 404:
            return b"[]"
        # A refused key fails for every share; anything else may be this one alone.
        raise (PriceError if exc.code in (401, 403) else BadShare)(f"Tiingo answered HTTP {exc.code}") from None
    except OSError as exc:
        raise PriceError(f"Tiingo could not be reached ({type(exc).__name__})") from None


def choose(listing: bytes, count: int = SHARES) -> list[str]:
    """The shares to test on: the same answer every time, and blind to how each one turned out."""
    with zipfile.ZipFile(io.BytesIO(listing)) as z:
        rows = list(csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), encoding="utf-8")))
    # A reused ticker can return the wrong company, so those are left out.
    uses = Counter(r["ticker"] for r in rows)
    fit = {
        r["ticker"] for r in rows
        if r["assetType"] == "Stock" and r["priceCurrency"] == "USD" and r["exchange"] in ("NYSE", "NASDAQ", "AMEX")
        and re.fullmatch(r"[A-Z]{1,4}", r["ticker"])  # longer ones are mostly warrants, rights and units
        and uses[r["ticker"]] == 1 and r["startDate"] and r["endDate"] >= LISTED_UNTIL
    }
    if len(fit) < count:
        raise PriceError(f"only {len(fit)} shares fit; expected at least {count}")
    return sorted(sorted(fit, key=lambda t: hashlib.sha256(t.encode()).hexdigest())[:count]) + [MARKET]


def parse(ticker: str, answer: bytes) -> list[dict]:
    """Checked rows, oldest first. An empty list means Tiingo holds nothing for it."""
    try:
        rows = [{"ticker": ticker, "day": r["date"][:10]} | {ours: float(r[theirs]) for ours, theirs in FIELDS.items()}
                for r in json.loads(answer)]
        days = [datetime.strptime(r["day"], "%Y-%m-%d").replace(tzinfo=UTC) for r in rows]
    except (ValueError, KeyError, TypeError):
        raise BadShare("unexpected answer from Tiingo") from None
    if days != sorted(set(days)) or any(r["close"] <= 0 or r["split_factor"] <= 0 for r in rows):
        raise BadShare("repeated days or impossible prices")
    return rows


def save(path: Path, rows: list[dict], today: str) -> int:
    """Write one share's history. Returns how many days already held have a new closing price."""
    revised = 0
    if path.exists():
        with gzip.open(path, "rt", newline="") as fh:
            before = {r["day"]: float(r["close"]) for r in csv.DictReader(fh)}
        after = {r["day"]: r["close"] for r in rows}
        revised = sum(after.get(day) != close for day, close in before.items())
        if revised:
            old = path.parent / "revised"
            old.mkdir(exist_ok=True)
            os.replace(path, old / f"{path.name.split('.')[0]}-{today}.csv.gz")
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", newline="") as fh:
        out = csv.DictWriter(fh, COLUMNS)
        out.writeheader()
        out.writerows(rows)
    os.replace(tmp, path)
    return revised


def closes(rows: list[dict]) -> dict[str, dict]:
    """The latest close, the one a week before it and the last one of the year before, in today's shares."""
    held, shares = [], 1.0
    for row in reversed(rows):  # a 5 for 1 split makes every earlier price five times too high
        held.append((date.fromisoformat(row["day"]), row["close"] / shares))
        shares *= row["split_factor"]
    if not held:
        raise BadShare("no prices")
    latest = held[0][0]
    picked = {"latest": latest, "week_before": latest - timedelta(days=7), "last_year": date(latest.year - 1, 12, 31)}
    out = {}
    for name, until in picked.items():
        found = next((h for h in held if h[0] <= until), None)
        if found is None:
            raise BadShare(f"no price for {name}")
        out[name] = {"day": found[0].isoformat(), "close": round(found[1], 4)}
    return out


def for_digest(dest: Path, key: str, now: datetime, getter: Get = get) -> bool:
    """Write the digest's prices, at most once a day. The old file stays if anything goes wrong."""
    if dest.exists() and now.timestamp() - dest.stat().st_mtime < DIGEST_AGE:
        return False
    start = f"{(now - timedelta(days=10)).year - 1}-12-15"
    shares = {t: closes(parse(t, getter(PRICES_URL.format(ticker=t, start=start), key))) for t in DIGEST_SHARES}
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps({"fetched": now.isoformat(timespec="seconds"), "shares": shares}) + "\n")
    os.replace(tmp, dest)
    os.utime(dest, (now.timestamp(), now.timestamp()))
    return True


def to_parquet(folder: Path, dest: Path, scratch: Path) -> int:
    db = duckdb.connect(config={
        "memory_limit": "1GB", "threads": 2, "temp_directory": str(scratch),
        "autoinstall_known_extensions": False, "autoload_known_extensions": False,
    })
    try:
        db.read_csv(str(folder / "*.csv.gz"), header=True, columns=COLUMNS).order("ticker, day").write_parquet(
            str(dest), compression="snappy")
        return db.read_parquet(str(dest)).count("*").fetchall()[0][0]
    finally:
        db.close()


def run(folder: Path, bucket: Bucket, key: str, now: datetime, getter: Get = get,
        pause: float = 1.0) -> tuple[int, int, list[str], str | None]:
    """Returns how many histories are still due, how many days were revised, the shares set
    aside, and what was sent."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    chosen, sent = folder / "shares.txt", folder / "sent.txt"
    if not chosen.exists():
        chosen.write_text("\n".join(choose(getter(LIST_URL, None))) + "\n")
    files = {t: folder / f"{t}.csv.gz" for t in chosen.read_text().split()}

    def age(path: Path) -> float:
        return now.timestamp() - path.stat().st_mtime if path.exists() else float("inf")

    def aside(ticker: str) -> Path:
        return folder / f"{ticker}.aside"

    def waiting() -> list[str]:
        late = [t for t in files if age(files[t]) > MAX_AGE and age(aside(t)) > RETRY_AFTER]
        return sorted(late, key=lambda t: -age(files[t]))

    due = waiting()
    revised = 0
    for ticker in due[:PER_RUN]:
        try:
            rows = parse(ticker, getter(PRICES_URL.format(ticker=ticker, start=FIRST_DAY), key))
        except LimitReached:
            break
        except BadShare as exc:
            # A history we already hold is kept and still used.
            aside(ticker).write_text(f"{exc}\n")
            os.utime(aside(ticker), (now.timestamp(), now.timestamp()))
        else:
            revised += save(files[ticker], rows, f"{now:%Y%m%d}")
            os.utime(files[ticker], (now.timestamp(), now.timestamp()))
            aside(ticker).unlink(missing_ok=True)
        time.sleep(pause)
    left = len(waiting())
    bad = [t for t in files if aside(t).exists()]
    if len(bad) > MAX_ASIDE or MARKET in bad:
        raise PriceError(f"{len(bad)} shares can't be used, too many or the market itself: {' '.join(bad[:10])}")
    newest = str(max((p.stat().st_mtime for p in files.values() if p.exists()), default=0))
    if left or (sent.exists() and sent.read_text() == newest):
        return left, revised, bad, None
    with tempfile.TemporaryDirectory(prefix="prices-") as tmp:
        parquet = Path(tmp) / "prices.parquet"
        name = f"{PREFIX}{now:%Y%m%dT%H%M%SZ}-rows{to_parquet(folder, parquet, Path(tmp))}.parquet"
        bucket.put(name, parquet)
    sent.write_text(newest)
    return 0, revised, bad, name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.reporting.prices", description=__doc__.splitlines()[0])
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--questions", type=Path, required=True)
    parser.add_argument("--digest-file", type=Path, required=True)
    parser.add_argument("--paper", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    from agent_platform.investment import paper  # noqa: PLC0415 - both import this module
    from agent_platform.reporting import daily_prices  # noqa: PLC0415

    asked = 0

    def counted(url: str, key: str | None) -> bytes:
        nonlocal asked
        asked += 1
        return get(url, key)

    os.umask(0o077)
    now = datetime.now(UTC)
    at = now.isoformat(timespec="seconds")
    try:
        settings = fetch.load_settings(args.settings)
        bucket = Bucket(settings.oci_bin, settings.oci_config, bucket=BUCKET)
        args.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if sent := questions.send(args.questions, args.folder / "questions-sent.txt", bucket, now):
            print(f"{at} PASS  sent {sent}")
        key = fetch.fetch_secret(fetch.TIINGO, settings).decode("ascii", "replace").strip()
        if not KEY.fullmatch(key):
            raise PriceError(f"{fetch.TIINGO} does not look like a Tiingo key")
        try:
            if for_digest(args.digest_file, key, now):
                print(f"{at} PASS  prices for the weekly digest")
        except PriceError as exc:  # the sweeps' prices matter more, so carry on
            print(f"{at} FAIL  prices for the weekly digest: {exc}", file=sys.stderr)
        left, revised, bad, name = run(args.folder, bucket, key, now, counted)
        if registry.load(args.registry).broker_gateway.orders_on:
            try:
                daily_prices.fetch_pound(args.folder, key, now, counted)
            except PriceError as exc:  # no rate means no practice plan, and nothing else
                print(f"{at} FAIL  the pound's rate: {exc}", file=sys.stderr)
        # The allowance is shared, and a history that is due comes first.
        waiting = daily_prices.fetch(args.folder, key, now, PER_RUN - asked, get) if paper.live(args.paper) else 0
        textfile.write(args.textfile_dir, "prices.prom", [
            textfile.Gauge("platform_prices_last_run_timestamp_seconds", "Last run that worked.", now.timestamp()),
            textfile.Gauge("platform_prices_due", "Histories missing or over four weeks old.", left),
            textfile.Gauge("platform_prices_daily_waiting", "Shares whose newest day is still to be fetched.", waiting),
            textfile.Gauge("platform_prices_set_aside", "Shares whose history can't be used.", len(bad)),
        ])
    except (PriceError, paper.PaperError, BackupError, fetch.SecretError, OSError, ValueError, duckdb.Error, zipfile.BadZipFile) as exc:
        print(f"{at} FAIL  {exc}", file=sys.stderr)
        return 1
    print(f"{at} PASS  {left} histories due, {revised} days revised, set aside: {' '.join(bad) or 'none'}, "
          f"{f'sent {name}' if name else 'nothing to send'}")
    return 0


if __name__ == "__main__":
    # Run the imported copy, so its exceptions are the same ones daily_prices.py knows.
    from agent_platform.host.runs import measured
    from agent_platform.reporting import prices

    sys.exit(measured("prices", prices.main))
