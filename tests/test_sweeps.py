"""The strategy sweeps: the rules, the questions and the luck check (B135, B137, B138, B147).

The database's copy of the rules can't run here. It checks itself against the answers held in
sweeps.sql before any work, and these tests keep those answers the same as backtest.py's.
"""

from __future__ import annotations

import json
import re
from dataclasses import astuple, fields, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from agent_platform.investment import backtest
from agent_platform.investment.backtest import RANGES, Day, History, Prices, Settings
from agent_platform.reporting import questions

ROOT = Path(__file__).parent.parent
SQL = "".join((ROOT / "infra" / "oci" / "reporting" / f).read_text() for f in ("sweeps.sql", "sweep-views.sql"))
QUESTIONS = yaml.safe_load((ROOT / "config" / "sweep-questions.yaml").read_text())


@pytest.fixture(scope="module")
def sample() -> Prices:
    return Prices(backtest.sample(), backtest.SAMPLE_START)


# --- the matching check (B135) ---------------------------------------------------------

def test_the_database_checks_itself_against_these_answers():
    held = re.search(r"c_answers CONSTANT VARCHAR2\(8000\) := '(.+?)';", SQL, re.DOTALL).group(1)
    assert json.loads(held) == json.loads(backtest.answers_json()), (
        "paste the output of python -m agent_platform.investment.backtest into sweeps.sql")
    # No work starts before the check, and nothing is scheduled if it fails.
    work = SQL.split("PROCEDURE work(p_minutes NUMBER DEFAULT 55) IS", 1)[1]
    assert work.index("check_rules;") < work.index("WHILE")
    assert SQL.rindex("reporting.sweeps.check_rules;") < SQL.index("DBMS_SCHEDULER.CREATE_JOB(")


def test_the_sample_covers_every_setting_and_awkward_case(sample):
    for field in fields(Settings):
        assert len({getattr(s, field.name) for s in backtest.SAMPLE_SETTINGS}) > 1, field.name
    rows = list(backtest.sample())
    assert min(sample.last) < sample.days and max(sample.first) > 1, "late starts and early ends"
    assert not any(sample.fit[5]) or not any(sample.fit[6]), "a share that hardly trades is never picked"
    assert not any(sample.fit[6])
    assert any(r.open == 0 for r in rows) and any(r.low == 0 for r in rows)
    assert len([r for r in rows if r.share == 1]) < sample.days, "missing days"


def test_every_sweep_job_gives_way_to_other_work():
    jobs = SQL.split("DBMS_SCHEDULER.CREATE_JOB(")[1:]
    assert len(jobs) == 3 and all("job_class       => 'LOW'" in j.split(");")[0] for j in jobs)


# --- the rules -------------------------------------------------------------------------

def made_up(shares: list[list[float]], start: int = 260) -> Prices:
    """Share 0 is the market. Every share opens at its close, with no lower price in the day."""
    return Prices((Day(s, d, c, c, c, 1e9, c) for s, closes in enumerate(shares)
                   for d, c in enumerate(closes, 1)), start)


def wave(rate: float, days: int = 520, swing: float = 0.004) -> list[float]:
    return [50 * (1 + rate) ** d * (1 + swing * ((d * 7919) % 13 - 6) / 6) for d in range(days)]


def test_a_stop_never_moves_down_and_a_gap_sells_at_the_open():
    rising = wave(0.002)
    crash = rising[:400] + [p * 0.5 for p in rising[400:]]
    prices = made_up([wave(0.001), crash, wave(0.0015, swing=0.01)])
    one = Settings(regime=0, max_correlation=100)
    history = History(prices, 0)
    # It falls by half overnight, so a 12% stop still loses half of a position of under 10%.
    assert 0.03 < history.test(one).max_drawdown < 0.06
    # The same share rising first: a stop that follows the price sells no later than one that doesn't.
    slide = rising[:400] + [rising[399] * 0.99 ** d for d in range(120)]
    history = History(made_up([wave(0.001), slide, wave(0.0015, swing=0.01)]), 0)
    slow = replace(one, review_days=63, gate_days=250)
    assert history.test(slow).max_drawdown < history.test(replace(slow, trailing=0)).max_drawdown


def test_nothing_is_bought_while_the_market_is_below_its_average():
    prices = made_up([wave(-0.002), wave(0.002), wave(0.0015)])
    history = History(prices, 0)
    assert history.test(Settings(regime=1)).trades == 0
    assert history.test(Settings(regime=0, max_correlation=100)).trades > 0


def test_a_share_too_like_one_already_held_is_passed_over():
    twin = wave(0.002)
    prices = made_up([wave(0.001), twin, [p * 2 for p in twin]])
    assert History(prices, 0).test(Settings(max_correlation=80)).trades == 1
    assert History(prices, 0).test(Settings(max_correlation=100)).trades == 2


def test_today_never_depends_on_tomorrow():
    """Changing the last 100 days leaves every pick before them alone."""
    rows = list(backtest.sample())
    changed = [r if r.day <= 800 else replace(r, open=r.open * 2, low=r.low * 2, close=r.close * 2,
                                              adj_close=r.adj_close * (1 + r.share % 5)) for r in rows]
    s = Settings(regime=0)
    a, b = (History(Prices(x, backtest.SAMPLE_START), 0) for x in (rows, changed))
    for day in range(300, 800, 21):
        assert a.picks(s, day, [], 2) == b.picks(s, day, [], 2)


# --- the luck check (B137) -------------------------------------------------------------

def test_a_shuffled_history_keeps_the_market_and_loses_the_order(sample):
    real, one, again, two = (History(sample, n) for n in (0, 1, 1, 2))
    assert one.close == again.close and one.close != two.close, "the same number is always the same history"
    # The market ends where it did, by another road.
    assert one.close[0][-1] == pytest.approx(real.close[0][-1]) and one.close[0][400] != real.close[0][400]
    # Each month, the shares that could be picked swap their moves with each other: none lost or repeated.
    assert all(sorted(month) == list(range(sample.shares + 1)) for month in one.source)
    moved = [sum(i != s for i, s in enumerate(month)) for month in one.source]
    assert sum(moved) > 200 and moved[-1] == 0


def test_a_variant_must_beat_everything_tried_on_95_of_100_shuffles():
    assert "c_shuffles   CONSTANT PLS_INTEGER := 100;" in SQL
    scores = SQL.split("VIEW reporting.sweep_scores AS", 1)[1].split(";", 1)[0]
    # The bar is over every result on that shuffle, not only the same question's.
    assert "MAX(r.score) AS bar" in scores and "GROUP BY r.history" in scores and "question" not in scores
    # Joined once. Looked up for each variant, it passed the reader's 30 seconds of CPU on 23 December 2026.
    assert "LEFT JOIN bars b ON r.score > b.bar" in scores and "(SELECT COUNT" not in scores
    answers = SQL.split("VIEW reporting.sweep_answers AS", 1)[1].split(";", 1)[0]
    assert "d.pieces_done = 101 AND t.shuffles_beaten >= 95" in answers
    status = SQL.split("VIEW reporting.sweep_status AS", 1)[1].split(";", 1)[0]
    assert status.count("reporting.sweep_answers") == 1, "each read works everything out again"


def test_every_variant_is_recorded_or_the_piece_fails():
    work = SQL.split("PROCEDURE work(p_minutes NUMBER DEFAULT 55) IS", 1)[1]
    assert work.index("-20013") < work.index("SET finished_at = SYSTIMESTAMP")
    assert not re.search(r"(DELETE|TRUNCATE|DROP)[^;]*sweep_(results|variants)\b", SQL, re.IGNORECASE)


# --- the questions (B138) --------------------------------------------------------------

def test_every_question_says_what_it_could_change():
    asked = questions.expand(QUESTIONS)
    assert len(asked) == len(QUESTIONS)
    for q in asked:
        assert q["changes"] and q["changes_when"]
        assert q["variants"][0] == astuple(Settings()), "the current rules come first"
        assert len(q["variants"]) == len(set(q["variants"]))


GOOD = {"id": "a-question", "question": "Is a wider stop better than this one?", "vary": {"stop": [12, 15]},
        "changes_when": "A wider stop scores higher than now."}


@pytest.mark.parametrize("bad", [
    {"changes_when": ""}, {"changes_when": None}, {"question": "?"}, {"id": "Not An Id"}, {"vary": {}},
    {"vary": {"stop": [12]}}, {"vary": {"stop": [9, 12]}}, {"vary": {"stop": [12, 16]}}, {"vary": {"risk": [100, 101]}},
    {"vary": {"max_position": [10, 50]}}, {"vary": {"stop": ["12", 13]}}, {"extra": 1},
    {"vary": {"gate_days": list(range(50, 250)), "lookback": list(range(63, 252))}},
])
def test_a_question_without_a_use_or_outside_the_limits_is_refused(bad):
    questions.expand([GOOD])
    with pytest.raises(questions.QuestionError):
        questions.expand([GOOD | bad])


def test_the_database_has_the_same_limits_in_the_same_order():
    table = SQL.split("reporting.sweep_variants (", 1)[1].split("\n);", 1)[0]
    held = {m[0]: tuple(map(int, m[1:])) for m in re.findall(r"CHECK \((\w+) (?:BETWEEN|IN) \(?(\d+)(?: AND|,) (\d+)", table)}
    assert held == RANGES and list(held) == list(RANGES) == [f.name for f in fields(Settings)]
    asked = SQL.split("PROCEDURE take_questions(p_list CLOB) IS", 1)[1]
    assert re.findall(r"(\w+) NUMBER PATH '\$\[(\d+)\]'", asked)[:10] == [(n, str(i)) for i, n in enumerate(RANGES)]


def test_questions_are_sent_only_when_they_change(tmp_path):
    source, sent, now = tmp_path / "q.json", tmp_path / "sent.txt", datetime(2026, 12, 23, 12, tzinfo=UTC)

    class FakeBucket:
        held: dict = {}

        def put(self, name, file):
            self.held[name] = json.loads(file.read_text())

    source.write_text(json.dumps([GOOD]))
    assert questions.send(source, sent, FakeBucket(), now) == "questions/20261223T120000Z.json"
    assert questions.send(source, sent, FakeBucket(), now) is None
    [body] = FakeBucket.held.values()
    assert [v[6] for v in body[0]["variants"]] == [12, 15]
    pattern = re.search(r"REGEXP_SUBSTR\(object_name, '([^']+)'", SQL).group(1)
    assert re.search(pattern, next(iter(FakeBucket.held)))
    source.write_text(json.dumps([GOOD | {"vary": {"stop": [12, 14]}}]))
    assert questions.send(source, sent, FakeBucket(), now) is not None


def test_the_database_waits_for_the_watchman_and_takes_only_what_was_asked():
    """B401. The watchman's results are checked like anything from outside."""
    work = SQL.split("PROCEDURE work(p_minutes NUMBER DEFAULT 55) IS", 1)[1]
    assert "p.added_at < SYSTIMESTAMP - INTERVAL '1' DAY" in work and "reporting.watchman_loads" in work
    take = SQL.split("PROCEDURE take_results(p_file VARCHAR2, p_body CLOB) IS", 1)[1].split("END;\n\n", 1)[0]
    assert "l_named != p_file" in take and "JOIN reporting.sweep_question_variants" in take
    assert "IF l_missing = 0 THEN" in take
    assert "__RESULTS_URI__" in SQL
    assert "sweeps//__RESULTS_URI__/" in (ROOT / "scripts" / "reporting-db.sh").read_text()
