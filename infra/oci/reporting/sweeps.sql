-- The strategy sweeps (decisions B135, B137, B138 and B147). scripts/reporting-db.sh prices fills
-- in __QUESTIONS_URI__, puts sweep-views.sql in its place and runs this as ADMIN after prices.sql
-- and views.sql. Safe to run again: results stay.

-- Workers hold the package while they run, so they stop first. An unfinished piece starts again.
BEGIN
  FOR j IN (SELECT job_name FROM dba_scheduler_jobs
             WHERE owner = 'REPORTING'
               AND (job_name LIKE 'SWEEP%' OR job_name IN ('LOAD_QUESTIONS_HOURLY', 'LOAD_WATCHMAN_HOURLY'))) LOOP
    DBMS_SCHEDULER.DROP_JOB('REPORTING.' || j.job_name, force => TRUE);
  END LOOP;
END;
/

CREATE TABLE IF NOT EXISTS reporting.sweep_questions (
  question_id  VARCHAR2(60)   PRIMARY KEY,
  priority     NUMBER         NOT NULL,
  question     VARCHAR2(500)  NOT NULL,
  changes      VARCHAR2(500)  NOT NULL,
  changes_when VARCHAR2(500)  NOT NULL,
  active       VARCHAR2(1)    NOT NULL CHECK (active IN ('Y', 'N'))
);

-- Every combination ever tried, once. The ranges are the ones in backtest.py (B139).
CREATE TABLE IF NOT EXISTS reporting.sweep_variants (
  variant_id      NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  gate_days       NUMBER(3) NOT NULL CHECK (gate_days BETWEEN 50 AND 250),
  regime          NUMBER(1) NOT NULL CHECK (regime IN (0, 1)),
  lookback        NUMBER(3) NOT NULL CHECK (lookback BETWEEN 63 AND 252),
  skip            NUMBER(2) NOT NULL CHECK (skip BETWEEN 0 AND 42),
  momentum_weight NUMBER(3) NOT NULL CHECK (momentum_weight BETWEEN 0 AND 100),
  max_correlation NUMBER(3) NOT NULL CHECK (max_correlation BETWEEN 30 AND 100),
  stop            NUMBER(2) NOT NULL CHECK (stop BETWEEN 10 AND 15),
  trailing        NUMBER(1) NOT NULL CHECK (trailing IN (0, 1)),
  risk            NUMBER(3) NOT NULL CHECK (risk BETWEEN 50 AND 100),
  review_days     NUMBER(2) NOT NULL CHECK (review_days BETWEEN 5 AND 63),
  UNIQUE (gate_days, regime, lookback, skip, momentum_weight, max_correlation, stop, trailing, risk, review_days)
);

CREATE TABLE IF NOT EXISTS reporting.sweep_question_variants (
  question_id   VARCHAR2(60) NOT NULL REFERENCES reporting.sweep_questions,
  variant_id    NUMBER       NOT NULL REFERENCES reporting.sweep_variants,
  current_rules VARCHAR2(1)  NOT NULL CHECK (current_rules IN ('Y', 'N')),
  PRIMARY KEY (question_id, variant_id)
);

-- One piece of work: a question's variants on one history, for one load of prices.
CREATE TABLE IF NOT EXISTS reporting.sweep_pieces (
  prices_file VARCHAR2(200) NOT NULL,
  question_id VARCHAR2(60)  NOT NULL REFERENCES reporting.sweep_questions,
  history     NUMBER(3)     NOT NULL,
  finished_at TIMESTAMP WITH TIME ZONE,
  PRIMARY KEY (prices_file, question_id, history)
);

-- History 0 is what happened; 1 to 100 are shuffled. Variant 0 is buying and holding the market.
CREATE TABLE IF NOT EXISTS reporting.sweep_results (
  prices_file   VARCHAR2(200) NOT NULL,
  history       NUMBER(3)     NOT NULL,
  variant_id    NUMBER        NOT NULL,
  score         BINARY_DOUBLE NOT NULL,
  annual_return BINARY_DOUBLE NOT NULL,
  max_drawdown  BINARY_DOUBLE NOT NULL,
  trades        NUMBER        NOT NULL,
  PRIMARY KEY (prices_file, history, variant_id)
);

CREATE TABLE IF NOT EXISTS reporting.question_loads (
  object_name VARCHAR2(200) PRIMARY KEY,
  loaded_at   TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL
);

-- The watchman runs new tests first (B401). A worker here takes a piece only after it has waited a
-- day with nothing arriving from the watchman.
BEGIN
  EXECUTE IMMEDIATE 'ALTER TABLE reporting.sweep_pieces ADD (added_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP)';
EXCEPTION
  WHEN OTHERS THEN
    IF SQLCODE != -1430 THEN RAISE; END IF; -- the column is already there
END;
/

CREATE TABLE IF NOT EXISTS reporting.watchman_loads (
  object_name VARCHAR2(200) NOT NULL,
  checksum    VARCHAR2(200) NOT NULL,
  loaded_at   TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
  PRIMARY KEY (object_name, checksum)
);

CREATE OR REPLACE PACKAGE reporting.sweeps AUTHID DEFINER AS
  PROCEDURE check_rules;                     -- fails unless the rules match backtest.py (B135)
  PROCEDURE take_questions(p_list CLOB);     -- config/sweep-questions.yaml, as JSON (B138)
  PROCEDURE load_questions;                  -- the newest list from the bucket
  PROCEDURE take_results(p_file VARCHAR2, p_body CLOB); -- one finished piece from the watchman (B401)
  PROCEDURE load_watchman;                   -- the watchman's new results from their bucket
  PROCEDURE work(p_minutes NUMBER DEFAULT 55);
END;
/

CREATE OR REPLACE PACKAGE BODY reporting.sweeps AS
  -- The rules follow src/agent_platform/investment/backtest.py line by line. Change both together.
  c_cost       CONSTANT BINARY_DOUBLE := 0.0025d;
  c_year       CONSTANT PLS_INTEGER := 252;
  c_month      CONSTANT PLS_INTEGER := 21;
  c_shuffles   CONSTANT PLS_INTEGER := 100;
  c_first_test CONSTANT DATE := DATE '2015-01-01';

  TYPE doubles IS TABLE OF BINARY_DOUBLE;
  TYPE ints IS TABLE OF PLS_INTEGER;
  TYPE settings IS RECORD (
    gate_days PLS_INTEGER, regime PLS_INTEGER, lookback PLS_INTEGER, skip PLS_INTEGER,
    momentum_weight PLS_INTEGER, max_correlation PLS_INTEGER, stop PLS_INTEGER, trailing PLS_INTEGER,
    risk PLS_INTEGER, review_days PLS_INTEGER);
  TYPE result IS RECORD (
    score BINARY_DOUBLE, annual_return BINARY_DOUBLE, max_drawdown BINARY_DOUBLE, trades PLS_INTEGER);

  -- Prices as they happened. A share's day is at (share - 1) * g_days + day.
  g_days PLS_INTEGER; g_shares PLS_INTEGER; g_start PLS_INTEGER;
  g_market doubles; g_market_close BINARY_DOUBLE;
  g_first ints; g_last ints; g_first_close doubles;
  g_excess doubles; g_open doubles; g_low doubles; g_fit ints;
  -- While a share is being added.
  a_close BINARY_DOUBLE; a_recent BINARY_DOUBLE; a_traded doubles;
  -- The history being tested.
  h_market doubles; h_market_sum doubles; h_market_close doubles;
  h_close doubles; h_sum doubles; h_y doubles; h_yy doubles; h_dy doubles;
  h_source ints; -- at month * g_shares + share
  g_random NUMBER;

  -- backtest.py prints this: each line is ten settings, the history and the four results.
  c_answers CONSTANT VARCHAR2(8000) := '[[200,1,252,21,60,80,12,1,100,21,0,1.6824656685,0.1272092842,0.0628382895,77],
[200,1,252,21,60,80,12,1,100,21,1,0.8990034164,0.0650597896,0.0486861788,70],
[200,1,252,21,60,80,12,1,100,21,2,1.4005055602,0.1232555208,0.084683974,84],
[50,1,252,21,60,80,10,1,100,5,0,1.8375302681,0.1785610575,0.0818418302,194],
[50,1,252,21,60,80,10,1,100,5,1,0.6750007549,0.0552886053,0.0671786199,228],
[50,1,252,21,60,80,10,1,100,5,2,0.7604041758,0.0749725776,0.0752440974,246],
[250,0,252,21,60,80,12,0,100,21,0,2.3885588645,0.2665512985,0.0738715025,47],
[250,0,252,21,60,80,12,0,100,21,1,0.9552456521,0.0918403338,0.0977025498,61],
[250,0,252,21,60,80,12,0,100,21,2,2.061000991,0.2410081921,0.1010638602,35],
[200,1,63,0,0,80,12,1,50,21,0,1.603335828,0.0649617642,0.0254687204,83],
[200,1,63,0,0,80,12,1,50,21,1,0.3205336673,0.0110359034,0.0431918654,77],
[200,1,63,0,0,80,12,1,50,21,2,1.4136366589,0.0758832434,0.0556711251,100],
[200,1,126,42,100,80,15,1,100,21,0,1.4721133301,0.1020649558,0.0610127451,73],
[200,1,126,42,100,80,15,1,100,21,1,0.5060858382,0.0328072043,0.0582902582,74],
[200,1,126,42,100,80,15,1,100,21,2,1.3372933247,0.109410996,0.0961115271,73],
[200,0,252,21,60,30,12,1,100,10,0,2.0462685881,0.2088446874,0.0622678823,112],
[200,0,252,21,60,30,12,1,100,10,1,1.0493974141,0.0982393955,0.0773646548,126],
[200,0,252,21,60,30,12,1,100,10,2,1.5587926359,0.1702191137,0.092637374,114],
[200,0,252,21,60,100,10,1,75,63,0,0.8734535822,0.0274800031,0.0407781039,37],
[200,0,252,21,60,100,10,1,75,63,1,0.0132700251,-4.83003e-05,0.0378172919,37],
[200,0,252,21,60,100,10,1,75,63,2,1.4120129015,0.0547609243,0.0466853617,39],
[100,0,252,21,60,60,10,0,50,5,0,1.7216940378,0.1554801657,0.0936004504,318],
[100,0,252,21,60,60,10,0,50,5,1,0.8209949932,0.0707721579,0.1173011582,344],
[100,0,252,21,60,60,10,0,50,5,2,1.3334099887,0.1301417171,0.0816162709,286]]';

  FUNCTION below(n PLS_INTEGER) RETURN PLS_INTEGER IS
  BEGIN
    g_random := MOD(g_random * 48271, 2147483647);
    RETURN MOD(g_random, n);
  END;

  PROCEDURE seed(p_seed PLS_INTEGER) IS
    l_skip PLS_INTEGER;
  BEGIN
    g_random := MOD(p_seed * 1000003, 2147483647);
    FOR i IN 1 .. 5 LOOP l_skip := below(2); END LOOP;
  END;

  PROCEDURE shuffle(p IN OUT NOCOPY ints) IS
    j PLS_INTEGER; keep PLS_INTEGER;
  BEGIN
    FOR i IN REVERSE 2 .. p.COUNT LOOP
      j := below(i) + 1;
      keep := p(i); p(i) := p(j); p(j) := keep;
    END LOOP;
  END;

  FUNCTION zeros(n PLS_INTEGER) RETURN doubles IS
    l doubles := doubles();
  BEGIN
    l.EXTEND(1); l(1) := 0; l.EXTEND(n - 1, 1);
    RETURN l;
  END;

  FUNCTION int_zeros(n PLS_INTEGER) RETURN ints IS
    l ints := ints();
  BEGIN
    l.EXTEND(1); l(1) := 0; l.EXTEND(n - 1, 1);
    RETURN l;
  END;

  -- Prices.__init__ ------------------------------------------------------------------------

  PROCEDURE begin_prices(p_shares PLS_INTEGER, p_start PLS_INTEGER, p_market doubles) IS
  BEGIN
    g_shares := p_shares; g_days := p_market.COUNT; g_start := p_start;
    g_market := zeros(g_days); g_market_close := p_market(1);
    FOR d IN 2 .. g_days LOOP g_market(d) := p_market(d) / p_market(d - 1); END LOOP;
    g_first := int_zeros(p_shares); g_last := int_zeros(p_shares); g_first_close := zeros(p_shares);
    g_excess := zeros(p_shares * g_days); g_open := zeros(p_shares * g_days);
    g_low := zeros(p_shares * g_days); g_fit := int_zeros(p_shares * g_days);
  END;

  PROCEDURE set_day(p_at PLS_INTEGER, p_day PLS_INTEGER, p_open BINARY_DOUBLE, p_low BINARY_DOUBLE,
                    p_close BINARY_DOUBLE, p_volume BINARY_DOUBLE) IS
  BEGIN
    g_open(p_at) := CASE WHEN p_open > 0 THEN p_open / p_close ELSE 1d END;
    g_low(p_at) := LEAST(CASE WHEN p_low > 0 THEN p_low / p_close ELSE 1d END, g_open(p_at), 1d);
    a_traded(p_day) := p_close * p_volume;
  END;

  PROCEDURE add_day(p_share PLS_INTEGER, p_day PLS_INTEGER, p_open BINARY_DOUBLE, p_low BINARY_DOUBLE,
                    p_close BINARY_DOUBLE, p_volume BINARY_DOUBLE, p_adj_close BINARY_DOUBLE) IS
    l_base PLS_INTEGER := (p_share - 1) * g_days;
    l_price BINARY_DOUBLE;
  BEGIN
    IF g_first(p_share) = 0 THEN
      g_first(p_share) := p_day; g_last(p_share) := p_day; g_first_close(p_share) := p_adj_close;
      a_close := p_adj_close; a_traded := zeros(g_days);
      set_day(l_base + p_day, p_day, p_open, p_low, p_close, p_volume);
      a_recent := a_traded(p_day);
      RETURN;
    END IF;
    -- A day without a price is a day when nothing moved and nothing traded.
    FOR d IN g_last(p_share) + 1 .. p_day LOOP
      l_price := CASE WHEN d < p_day THEN a_close ELSE p_adj_close END;
      g_excess(l_base + d) := l_price / a_close / g_market(d);
      a_close := l_price;
      g_open(l_base + d) := 1; g_low(l_base + d) := 1;
      IF d > 63 THEN a_recent := a_recent - a_traded(d - 63); END IF;
      IF d = p_day THEN
        set_day(l_base + d, d, p_open, p_low, p_close, p_volume);
        a_recent := a_recent + a_traded(d);
        IF d - g_first(p_share) >= c_year AND p_close >= 1 AND a_recent >= 1250000d * 63 THEN
          g_fit(l_base + d) := 1;
        END IF;
      END IF;
    END LOOP;
    g_last(p_share) := p_day;
  END;

  -- History.__init__ -----------------------------------------------------------------------

  PROCEDURE make_history(p_number PLS_INTEGER) IS
    l_blocks PLS_INTEGER := TRUNC((g_days - 1) / c_month);
    l_order ints := int_zeros(l_blocks);
    l_swap ints; l_from ints;
    b PLS_INTEGER; l_at PLS_INTEGER; l_base PLS_INTEGER;
    l_close BINARY_DOUBLE; l_total BINARY_DOUBLE; l_log BINARY_DOUBLE;
    y BINARY_DOUBLE; yy BINARY_DOUBLE; dy BINARY_DOUBLE;
  BEGIN
    IF h_close IS NULL OR h_close.COUNT != g_shares * g_days THEN
      h_close := zeros(g_shares * g_days); h_sum := zeros(g_shares * g_days);
      h_y := zeros(g_shares * g_days); h_yy := zeros(g_shares * g_days); h_dy := zeros(g_shares * g_days);
    END IF;
    h_source := int_zeros((l_blocks + 1) * g_shares);
    FOR k IN 0 .. l_blocks LOOP
      FOR s IN 1 .. g_shares LOOP h_source(k * g_shares + s) := s; END LOOP;
    END LOOP;
    FOR k IN 1 .. l_blocks LOOP l_order(k) := k - 1; END LOOP;
    IF p_number > 0 THEN
      seed(p_number);
      shuffle(l_order);
      FOR k IN 0 .. l_blocks - 1 LOOP
        l_swap := ints();
        FOR s IN 1 .. g_shares LOOP
          IF g_fit((s - 1) * g_days + k * c_month + 1) = 1 AND g_last(s) >= (k + 1) * c_month + 1 THEN
            l_swap.EXTEND; l_swap(l_swap.COUNT) := s;
          END IF;
        END LOOP;
        l_from := l_swap;
        shuffle(l_from);
        FOR i IN 1 .. l_swap.COUNT LOOP h_source(k * g_shares + l_swap(i)) := l_from(i); END LOOP;
      END LOOP;
    END IF;

    h_market := zeros(g_days); h_market_close := zeros(g_days); h_market_sum := zeros(g_days);
    l_close := g_market_close; l_total := l_close;
    h_market_close(1) := l_close; h_market_sum(1) := l_total;
    FOR d IN 2 .. g_days LOOP
      b := TRUNC((d - 2) / c_month); l_at := d - 2 - b * c_month;
      h_market(d) := CASE WHEN b < l_blocks THEN g_market(l_order(b + 1) * c_month + l_at + 2) ELSE g_market(d) END;
      l_close := l_close * h_market(d); l_total := l_total + l_close;
      h_market_close(d) := l_close; h_market_sum(d) := l_total;
    END LOOP;

    FOR s IN 1 .. g_shares LOOP
      l_base := (s - 1) * g_days;
      l_close := g_first_close(s); l_total := 0; y := 0; yy := 0; dy := 0;
      IF g_first(s) > 0 THEN
        b := TRUNC((g_first(s) - 2) / c_month); l_at := MOD(g_first(s) - 2, c_month);
        IF g_first(s) = 1 THEN b := 0; l_at := -1; END IF;
        FOR d IN g_first(s) .. g_last(s) LOOP
          IF d > g_first(s) THEN
            l_close := l_close * h_market(d) * g_excess((h_source(b * g_shares + s) - 1) * g_days + d);
          END IF;
          l_total := l_total + l_close;
          l_log := LN(l_close);
          y := y + l_log; yy := yy + l_log * l_log; dy := dy + l_log * d;
          h_close(l_base + d) := l_close; h_sum(l_base + d) := l_total;
          h_y(l_base + d) := y; h_yy(l_base + d) := yy; h_dy(l_base + d) := dy;
          l_at := l_at + 1;
          IF l_at = c_month THEN l_at := 0; b := b + 1; END IF;
        END LOOP;
      END IF;
    END LOOP;
  END;

  FUNCTION total(p_sums IN OUT NOCOPY doubles, p_base PLS_INTEGER, p_day PLS_INTEGER, p_over PLS_INTEGER)
    RETURN BINARY_DOUBLE IS
  BEGIN
    RETURN p_sums(p_base + p_day) - CASE WHEN p_day > p_over THEN p_sums(p_base + p_day - p_over) ELSE 0d END;
  END;

  FUNCTION smoothness(p_base PLS_INTEGER, p_day PLS_INTEGER, p_over PLS_INTEGER) RETURN BINARY_DOUBLE IS
    y BINARY_DOUBLE := total(h_y, p_base, p_day, p_over);
    n BINARY_DOUBLE := p_over;
    l_spread BINARY_DOUBLE; l_days BINARY_DOUBLE; l_together BINARY_DOUBLE;
  BEGIN
    l_spread := total(h_yy, p_base, p_day, p_over) - y * y / n;
    l_days := n * (n * n - 1d) / 12d;
    IF l_spread < 1e-9d THEN RETURN 0; END IF;
    l_together := total(h_dy, p_base, p_day, p_over) - y * (p_day - (n - 1d) / 2d);
    RETURN l_together * l_together / (l_days * l_spread);
  END;

  FUNCTION correlation(a PLS_INTEGER, b PLS_INTEGER, p_day PLS_INTEGER) RETURN BINARY_DOUBLE IS
    l_a PLS_INTEGER := (a - 1) * g_days; l_b PLS_INTEGER := (b - 1) * g_days;
    i BINARY_DOUBLE; j BINARY_DOUBLE;
    x BINARY_DOUBLE := 0; y BINARY_DOUBLE := 0; xx BINARY_DOUBLE := 0; yy BINARY_DOUBLE := 0; xy BINARY_DOUBLE := 0;
    l_spread BINARY_DOUBLE;
  BEGIN
    FOR d IN p_day - c_year + 1 .. p_day LOOP
      i := h_close(l_a + d) / h_close(l_a + d - 1) - 1d; j := h_close(l_b + d) / h_close(l_b + d - 1) - 1d;
      x := x + i; y := y + j; xx := xx + i * i; yy := yy + j * j; xy := xy + i * j;
    END LOOP;
    l_spread := (xx - x * x / 252d) * (yy - y * y / 252d);
    RETURN CASE WHEN l_spread > 1e-18d THEN (xy - x * y / 252d) / SQRT(l_spread) ELSE 0d END;
  END;

  FUNCTION picks(p settings, p_day PLS_INTEGER, p_held IN OUT NOCOPY ints, p_most PLS_INTEGER) RETURN ints IS
    l_share ints := ints(); l_momentum doubles := doubles(); l_smooth doubles := doubles(); l_rank doubles := doubles();
    l_chosen ints := ints();
    l_base PLS_INTEGER; n PLS_INTEGER := 0; l_best PLS_INTEGER; l_ok BOOLEAN;
    m_mean BINARY_DOUBLE := 0; m_scale BINARY_DOUBLE := 0; r_mean BINARY_DOUBLE := 0; r_scale BINARY_DOUBLE := 0;
    l_weight BINARY_DOUBLE := p.momentum_weight / 100d; l_gate BINARY_DOUBLE := p.gate_days;
  BEGIN
    FOR s IN 1 .. g_shares LOOP
      l_base := (s - 1) * g_days;
      IF g_fit(l_base + p_day) = 1 THEN
        IF h_close(l_base + p_day) > total(h_sum, l_base, p_day, p.gate_days) / l_gate THEN
          n := n + 1;
          l_share.EXTEND; l_momentum.EXTEND; l_smooth.EXTEND; l_rank.EXTEND;
          l_share(n) := s;
          l_momentum(n) := h_close(l_base + p_day - p.skip) / h_close(l_base + p_day - p.lookback) - 1d;
          l_smooth(n) := smoothness(l_base, p_day, p.lookback);
          m_mean := m_mean + l_momentum(n); m_scale := m_scale + l_momentum(n) * l_momentum(n);
          r_mean := r_mean + l_smooth(n); r_scale := r_scale + l_smooth(n) * l_smooth(n);
        END IF;
      END IF;
    END LOOP;
    IF n < 2 THEN RETURN l_chosen; END IF;
    m_mean := m_mean / n; m_scale := m_scale / n - m_mean * m_mean;
    r_mean := r_mean / n; r_scale := r_scale / n - r_mean * r_mean;
    m_scale := CASE WHEN m_scale > 1e-18d THEN SQRT(m_scale) ELSE 1d END;
    r_scale := CASE WHEN r_scale > 1e-18d THEN SQRT(r_scale) ELSE 1d END;
    FOR i IN 1 .. n LOOP
      l_rank(i) := l_weight * (l_momentum(i) - m_mean) / m_scale + (1d - l_weight) * (l_smooth(i) - r_mean) / r_scale;
    END LOOP;
    FOR k IN 1 .. LEAST(20, n) LOOP
      EXIT WHEN l_chosen.COUNT = p_most;
      l_best := 0;
      FOR i IN 1 .. n LOOP
        IF l_rank(i) IS NOT NULL THEN
          IF l_best = 0 THEN l_best := i;
          ELSIF l_rank(i) > l_rank(l_best) THEN l_best := i;
          END IF;
        END IF;
      END LOOP;
      l_rank(l_best) := NULL;
      l_ok := TRUE;
      FOR i IN 1 .. p_held.COUNT LOOP
        IF p_held(i) = l_share(l_best) THEN l_ok := FALSE; EXIT; END IF;
      END LOOP;
      IF l_ok THEN
        FOR i IN 1 .. p_held.COUNT LOOP
          IF correlation(l_share(l_best), p_held(i), p_day) * 100 > p.max_correlation THEN l_ok := FALSE; EXIT; END IF;
        END LOOP;
      END IF;
      IF l_ok THEN
        FOR i IN 1 .. l_chosen.COUNT LOOP
          IF correlation(l_share(l_best), l_chosen(i), p_day) * 100 > p.max_correlation THEN l_ok := FALSE; EXIT; END IF;
        END LOOP;
      END IF;
      IF l_ok THEN l_chosen.EXTEND; l_chosen(l_chosen.COUNT) := l_share(l_best); END IF;
    END LOOP;
    RETURN l_chosen;
  END;

  FUNCTION summary(p_total BINARY_DOUBLE, p_squares BINARY_DOUBLE, p_growth BINARY_DOUBLE,
                   p_deepest BINARY_DOUBLE, p_trades PLS_INTEGER) RETURN result IS
    n BINARY_DOUBLE := g_days - g_start; l_spread BINARY_DOUBLE; r result;
  BEGIN
    l_spread := (p_squares - p_total * p_total / n) / (n - 1d);
    r.score := CASE WHEN l_spread > 1e-18d THEN p_total / n / SQRT(l_spread) * SQRT(252d) ELSE 0d END;
    r.annual_return := POWER(p_growth, 252d / n) - 1d;
    r.max_drawdown := p_deepest; r.trades := p_trades;
    RETURN r;
  END;

  FUNCTION test(p settings) RETURN result IS
    l_cash BINARY_DOUBLE := 1; l_before BINARY_DOUBLE := 1; l_peak BINARY_DOUBLE := 1;
    l_target BINARY_DOUBLE := 0; l_total BINARY_DOUBLE := 0; l_squares BINARY_DOUBLE := 0; l_deepest BINARY_DOUBLE := 0;
    l_equity BINARY_DOUBLE; l_change BINARY_DOUBLE; l_invested BINARY_DOUBLE;
    l_close BINARY_DOUBLE; l_price BINARY_DOUBLE; l_open_at PLS_INTEGER;
    l_stop BINARY_DOUBLE := p.stop / 100d; l_risk BINARY_DOUBLE := p.risk; l_gate BINARY_DOUBLE := p.gate_days;
    l_trades PLS_INTEGER := 0; l_source PLS_INTEGER; l_base PLS_INTEGER; i PLS_INTEGER; l_room PLS_INTEGER;
    -- What is held, in the order it was bought.
    h_share ints := ints(); h_quantity doubles := doubles(); h_limit doubles := doubles(); h_sell ints := ints();
    l_kept ints; l_buys ints := ints();

    PROCEDURE sell(p_i PLS_INTEGER, p_price BINARY_DOUBLE) IS
    BEGIN
      l_cash := l_cash + h_quantity(p_i) * p_price * (1d - c_cost);
      l_trades := l_trades + 1;
      FOR k IN p_i .. h_share.COUNT - 1 LOOP
        h_share(k) := h_share(k + 1); h_quantity(k) := h_quantity(k + 1);
        h_limit(k) := h_limit(k + 1); h_sell(k) := h_sell(k + 1);
      END LOOP;
      h_share.TRIM; h_quantity.TRIM; h_limit.TRIM; h_sell.TRIM;
    END;
  BEGIN
    FOR d IN g_start .. g_days LOOP
      l_source := TRUNC((d - 2) / c_month) * g_shares;
      i := 1;
      WHILE i <= h_share.COUNT LOOP
        IF h_sell(i) = 1 THEN
          sell(i, h_close((h_share(i) - 1) * g_days + d) * g_open((h_source(l_source + h_share(i)) - 1) * g_days + d));
        ELSE i := i + 1;
        END IF;
      END LOOP;
      FOR k IN 1 .. l_buys.COUNT LOOP
        IF g_last(l_buys(k)) >= d AND l_target * (1d + c_cost) <= l_cash THEN
          l_price := h_close((l_buys(k) - 1) * g_days + d) * g_open((h_source(l_source + l_buys(k)) - 1) * g_days + d);
          h_share.EXTEND; h_quantity.EXTEND; h_limit.EXTEND; h_sell.EXTEND;
          h_share(h_share.COUNT) := l_buys(k); h_quantity(h_share.COUNT) := l_target / l_price;
          h_limit(h_share.COUNT) := l_price * (1d - l_stop); h_sell(h_share.COUNT) := 0;
          l_cash := l_cash - l_target * (1d + c_cost);
          l_trades := l_trades + 1;
        END IF;
      END LOOP;
      l_buys.DELETE;

      i := 1;
      WHILE i <= h_share.COUNT LOOP
        l_close := h_close((h_share(i) - 1) * g_days + d);
        l_open_at := (h_source(l_source + h_share(i)) - 1) * g_days + d;
        IF l_close * g_low(l_open_at) <= h_limit(i) THEN
          sell(i, LEAST(h_limit(i), l_close * g_open(l_open_at)));
        ELSIF g_last(h_share(i)) = d AND d < g_days THEN
          sell(i, l_close); -- its listing ended
        ELSE
          IF p.trailing = 1 AND l_close * (1d - l_stop) > h_limit(i) THEN h_limit(i) := l_close * (1d - l_stop); END IF;
          i := i + 1;
        END IF;
      END LOOP;
      l_equity := l_cash;
      FOR k IN 1 .. h_share.COUNT LOOP
        l_equity := l_equity + h_quantity(k) * h_close((h_share(k) - 1) * g_days + d);
      END LOOP;
      IF d > g_start THEN
        l_change := l_equity / l_before - 1d;
        l_total := l_total + l_change; l_squares := l_squares + l_change * l_change;
      END IF;
      l_before := l_equity;
      l_peak := GREATEST(l_peak, l_equity);
      l_deepest := GREATEST(l_deepest, 1d - l_equity / l_peak);

      IF MOD(d - g_start, p.review_days) = 0 AND d < g_days THEN
        l_kept := ints(); l_invested := 0;
        FOR k IN 1 .. h_share.COUNT LOOP
          l_base := (h_share(k) - 1) * g_days;
          IF h_close(l_base + d) < total(h_sum, l_base, d, p.gate_days) / l_gate THEN h_sell(k) := 1;
          ELSE
            l_kept.EXTEND; l_kept(l_kept.COUNT) := h_share(k);
            l_invested := l_invested + h_quantity(k) * h_close(l_base + d);
          END IF;
        END LOOP;
        IF p.regime = 0 OR h_market_close(d) >= total(h_market_sum, 0, d, p.gate_days) / l_gate THEN
          l_target := l_equity * LEAST(l_risk / 100d / p.stop, 0.1d);
          l_room := 0;
          WHILE l_room < 2 AND l_invested + (l_room + 1) * l_target <= 0.9d * l_equity LOOP l_room := l_room + 1; END LOOP;
          IF l_room > 0 THEN l_buys := picks(p, d, l_kept, l_room); END IF;
        END IF;
      END IF;
    END LOOP;
    RETURN summary(l_total, l_squares, l_before, l_deepest, l_trades);
  END;

  FUNCTION hold_market RETURN result IS
    l_total BINARY_DOUBLE := 0; l_squares BINARY_DOUBLE := 0; l_deepest BINARY_DOUBLE := 0;
    l_peak BINARY_DOUBLE := h_market_close(g_start); l_change BINARY_DOUBLE;
  BEGIN
    FOR d IN g_start + 1 .. g_days LOOP
      l_change := h_market_close(d) / h_market_close(d - 1) - 1d;
      l_total := l_total + l_change; l_squares := l_squares + l_change * l_change;
      l_peak := GREATEST(l_peak, h_market_close(d));
      l_deepest := GREATEST(l_deepest, 1d - h_market_close(d) / l_peak);
    END LOOP;
    RETURN summary(l_total, l_squares, h_market_close(g_days) / h_market_close(g_start), l_deepest, 1);
  END;

  -- The matching check (B135) ---------------------------------------------------------------

  FUNCTION move RETURN BINARY_DOUBLE IS
    l PLS_INTEGER;
  BEGIN
    l := below(1001); l := l + below(1001); l := l + below(1001);
    RETURN TO_BINARY_DOUBLE(l) / 1000d - 1.5d;
  END;

  PROCEDURE make_sample IS
    c_days CONSTANT PLS_INTEGER := 900;
    l_market doubles := zeros(c_days); l_spy doubles := zeros(c_days);
    l_first PLS_INTEGER; l_last PLS_INTEGER; l_missing BOOLEAN;
    l_price BINARY_DOUBLE; l_volume BINARY_DOUBLE; l_drift BINARY_DOUBLE; l_split BINARY_DOUBLE;
    l_own BINARY_DOUBLE; l_gap BINARY_DOUBLE; l_dip BINARY_DOUBLE; l_close BINARY_DOUBLE;
  BEGIN
    seed(2026);
    FOR d IN 1 .. c_days LOOP l_market(d) := move(); END LOOP;
    FOR s IN 0 .. 40 LOOP
      l_first := CASE WHEN MOD(s, 7) = 3 THEN 1 + below(400) ELSE 1 END;
      l_last := CASE WHEN MOD(s, 9) = 4 THEN 500 + below(350) ELSE c_days END;
      IF s = 5 THEN l_price := 0.8d; ELSE l_price := 20 + below(80); END IF;
      l_volume := CASE WHEN s = 6 THEN 100d ELSE 1000000d END;
      l_drift := TO_BINARY_DOUBLE(below(9) - 3) / 10000d; l_split := 1;
      FOR d IN 1 .. c_days LOOP
        IF s > 0 THEN l_own := move(); ELSE l_own := 0; END IF;
        l_gap := move(); l_dip := move(); l_missing := below(100) = 0;
        l_price := l_price * (1d + 0.001d + l_market(d) * 0.012d + l_drift + l_own * 0.03d);
        IF s = 8 AND d = 600 THEN l_split := 2; END IF;
        l_close := l_price / l_split;
        IF s = 0 THEN l_spy(d) := l_price;
        ELSIF d BETWEEN l_first AND l_last AND NOT (l_missing AND d > l_first AND d < l_last) THEN
          add_day(s, d,
            CASE WHEN s = 9 AND MOD(d, 50) = 0 THEN 0d ELSE l_close * (1d + l_gap * 0.01d) END,
            CASE WHEN s = 10 AND MOD(d, 50) = 0 THEN 0d ELSE l_close * (1d - ABS(l_dip) * 0.02d) END,
            l_close, l_volume * l_split, l_price);
        END IF;
      END LOOP;
      IF s = 0 THEN begin_prices(40, 300, l_spy); END IF;
    END LOOP;
  END;

  FUNCTION near(a BINARY_DOUBLE, b BINARY_DOUBLE) RETURN BOOLEAN IS
  BEGIN
    RETURN ABS(a - b) <= 1e-8d;
  END;

  PROCEDURE check_rules IS
    l_settings settings; l_result result; l_history PLS_INTEGER := -1; l_checked PLS_INTEGER := 0;
  BEGIN
    make_sample;
    FOR a IN (SELECT * FROM JSON_TABLE(c_answers, '$[*]' COLUMNS (
                gate_days NUMBER PATH '$[0]', regime NUMBER PATH '$[1]', lookback NUMBER PATH '$[2]',
                skip NUMBER PATH '$[3]', momentum_weight NUMBER PATH '$[4]', max_correlation NUMBER PATH '$[5]',
                stop NUMBER PATH '$[6]', trailing NUMBER PATH '$[7]', risk NUMBER PATH '$[8]',
                review_days NUMBER PATH '$[9]', history NUMBER PATH '$[10]', score NUMBER PATH '$[11]',
                annual_return NUMBER PATH '$[12]', max_drawdown NUMBER PATH '$[13]', trades NUMBER PATH '$[14]'))
              ORDER BY history) LOOP
      IF a.history != l_history THEN make_history(a.history); l_history := a.history; END IF;
      l_settings := settings(a.gate_days, a.regime, a.lookback, a.skip, a.momentum_weight, a.max_correlation,
                             a.stop, a.trailing, a.risk, a.review_days);
      l_result := test(l_settings);
      IF NOT (near(l_result.score, a.score) AND near(l_result.annual_return, a.annual_return)
              AND near(l_result.max_drawdown, a.max_drawdown) AND l_result.trades = a.trades) THEN
        RAISE_APPLICATION_ERROR(-20010, 'the rules differ from backtest.py: history ' || a.history || ', stop ' || a.stop
          || ', review ' || a.review_days || ', trades ' || l_result.trades || ' not ' || a.trades
          || ', score ' || TO_CHAR(l_result.score) || ' not ' || a.score);
      END IF;
      l_checked := l_checked + 1;
    END LOOP;
    IF l_checked != 24 THEN RAISE_APPLICATION_ERROR(-20011, l_checked || ' answers checked, not 24'); END IF;
  END;

  -- Questions (B138) ------------------------------------------------------------------------

  PROCEDURE take_questions(p_list CLOB) IS
  BEGIN
    LOCK TABLE reporting.sweep_questions IN EXCLUSIVE MODE;
    UPDATE reporting.sweep_questions SET active = 'N';
    FOR q IN (SELECT * FROM JSON_TABLE(p_list, '$[*]' COLUMNS (
                id VARCHAR2(60) PATH '$.id', priority FOR ORDINALITY, question VARCHAR2(500) PATH '$.question',
                changes VARCHAR2(500) PATH '$.changes', changes_when VARCHAR2(500) PATH '$.changes_when',
                variants CLOB FORMAT JSON PATH '$.variants'))) LOOP
      MERGE INTO reporting.sweep_questions t USING (SELECT q.id AS id FROM dual) s ON (t.question_id = s.id)
        WHEN MATCHED THEN UPDATE SET priority = q.priority, question = q.question, changes = q.changes,
                                     changes_when = q.changes_when, active = 'Y'
        WHEN NOT MATCHED THEN INSERT (question_id, priority, question, changes, changes_when, active)
                              VALUES (q.id, q.priority, q.question, q.changes, q.changes_when, 'Y');
      DELETE FROM reporting.sweep_question_variants WHERE question_id = q.id;
      FOR v IN (SELECT * FROM JSON_TABLE(q.variants, '$[*]' COLUMNS (
                  place FOR ORDINALITY,
                  gate_days NUMBER PATH '$[0]', regime NUMBER PATH '$[1]', lookback NUMBER PATH '$[2]',
                  skip NUMBER PATH '$[3]', momentum_weight NUMBER PATH '$[4]', max_correlation NUMBER PATH '$[5]',
                  stop NUMBER PATH '$[6]', trailing NUMBER PATH '$[7]', risk NUMBER PATH '$[8]',
                  review_days NUMBER PATH '$[9]'))) LOOP
        BEGIN
          INSERT INTO reporting.sweep_variants (gate_days, regime, lookback, skip, momentum_weight, max_correlation,
                                                stop, trailing, risk, review_days)
          VALUES (v.gate_days, v.regime, v.lookback, v.skip, v.momentum_weight, v.max_correlation,
                  v.stop, v.trailing, v.risk, v.review_days);
        EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; -- another question already tried it
        END;
        INSERT INTO reporting.sweep_question_variants (question_id, variant_id, current_rules)
          SELECT q.id, variant_id, CASE WHEN v.place = 1 THEN 'Y' ELSE 'N' END FROM reporting.sweep_variants t
           WHERE t.gate_days = v.gate_days AND t.regime = v.regime AND t.lookback = v.lookback AND t.skip = v.skip
             AND t.momentum_weight = v.momentum_weight AND t.max_correlation = v.max_correlation AND t.stop = v.stop
             AND t.trailing = v.trailing AND t.risk = v.risk AND t.review_days = v.review_days;
      END LOOP;
      -- Pieces that lack one of the question's variants are done again; finished tests are kept.
      UPDATE reporting.sweep_pieces p SET finished_at = NULL
       WHERE p.question_id = q.id AND p.finished_at IS NOT NULL
         AND EXISTS (SELECT 1 FROM reporting.sweep_question_variants qv
                      WHERE qv.question_id = q.id
                        AND NOT EXISTS (SELECT 1 FROM reporting.sweep_results r
                                         WHERE r.prices_file = p.prices_file AND r.history = p.history
                                           AND r.variant_id = qv.variant_id));
    END LOOP;
    COMMIT;
  EXCEPTION
    WHEN OTHERS THEN ROLLBACK; RAISE;
  END;

  PROCEDURE load_questions IS
    c_uri CONSTANT VARCHAR2(500) := '__QUESTIONS_URI__';
    l_name VARCHAR2(200); l_count NUMBER;
  BEGIN
    SELECT MAX(REGEXP_SUBSTR(object_name, '\d{8}T\d{6}Z\.json$')) INTO l_name
      FROM TABLE(DBMS_CLOUD.LIST_OBJECTS('OCI$RESOURCE_PRINCIPAL', c_uri));
    IF l_name IS NULL THEN RETURN; END IF;
    SELECT COUNT(*) INTO l_count FROM reporting.question_loads WHERE object_name = l_name;
    IF l_count > 0 THEN RETURN; END IF;
    take_questions(TO_CLOB(DBMS_CLOUD.GET_OBJECT('OCI$RESOURCE_PRINCIPAL', c_uri || l_name)));
    INSERT INTO reporting.question_loads (object_name) VALUES (l_name);
    COMMIT;
  END;

  -- The work itself -------------------------------------------------------------------------

  FUNCTION newest_prices RETURN VARCHAR2 IS
    l VARCHAR2(200);
  BEGIN
    SELECT MAX(object_name) KEEP (DENSE_RANK LAST ORDER BY loaded_at) INTO l FROM reporting.price_loads;
    RETURN l;
  END;

  PROCEDURE read_prices IS
    l_market doubles; l_start PLS_INTEGER; l_shares PLS_INTEGER;
    CURSOR c IS
      WITH days AS (SELECT day, ROW_NUMBER() OVER (ORDER BY day) AS n FROM reporting.prices WHERE ticker = 'SPY')
      SELECT DENSE_RANK() OVER (ORDER BY p.ticker) AS share_no, d.n, p.open, p.low, p.close, p.volume, p.adj_close
        FROM reporting.prices p JOIN days d ON d.day = p.day
       WHERE p.ticker != 'SPY' ORDER BY p.ticker, d.n;
    TYPE some_days IS TABLE OF c%ROWTYPE;
    l_days some_days;
  BEGIN
    SELECT adj_close BULK COLLECT INTO l_market FROM reporting.prices WHERE ticker = 'SPY' ORDER BY day;
    SELECT COUNT(*) + 1 INTO l_start FROM reporting.prices WHERE ticker = 'SPY' AND day < c_first_test;
    SELECT COUNT(DISTINCT ticker) INTO l_shares FROM reporting.prices WHERE ticker != 'SPY';
    IF l_start <= c_year OR l_market.COUNT < l_start + c_year THEN
      RAISE_APPLICATION_ERROR(-20012, 'the market history is too short: ' || l_market.COUNT || ' days');
    END IF;
    begin_prices(l_shares, l_start, l_market);
    OPEN c;
    LOOP
      FETCH c BULK COLLECT INTO l_days LIMIT 5000;
      FOR i IN 1 .. l_days.COUNT LOOP
        add_day(l_days(i).share_no, l_days(i).n, l_days(i).open, l_days(i).low, l_days(i).close, l_days(i).volume,
                l_days(i).adj_close);
      END LOOP;
      EXIT WHEN c%NOTFOUND;
    END LOOP;
    CLOSE c;
  END;

  PROCEDURE save(p_file VARCHAR2, p_history PLS_INTEGER, p_variant NUMBER, p result) IS
  BEGIN
    INSERT INTO reporting.sweep_results (prices_file, history, variant_id, score, annual_return, max_drawdown, trades)
      VALUES (p_file, p_history, p_variant, p.score, p.annual_return, p.max_drawdown, p.trades);
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; -- another worker just did it
  END;

  -- Every question has one piece for each history of the newest prices.
  PROCEDURE add_pieces(p_file VARCHAR2) IS
  BEGIN
    LOCK TABLE reporting.sweep_questions IN EXCLUSIVE MODE;
    INSERT INTO reporting.sweep_pieces (prices_file, question_id, history)
      SELECT p_file, q.question_id, h.n
        FROM reporting.sweep_questions q CROSS JOIN (SELECT LEVEL - 1 AS n FROM dual CONNECT BY LEVEL <= c_shuffles + 1) h
       WHERE q.active = 'Y'
         AND NOT EXISTS (SELECT 1 FROM reporting.sweep_pieces p
                          WHERE p.prices_file = p_file AND p.question_id = q.question_id AND p.history = h.n);
    COMMIT;
  END;

  -- What the watchman sends is checked like anything from outside: only the newest prices, only
  -- variants the question asks for, and a piece counts once all of them have a result.
  PROCEDURE take_results(p_file VARCHAR2, p_body CLOB) IS
    l_question VARCHAR2(60); l_history NUMBER; l_named VARCHAR2(200); l_missing NUMBER;
  BEGIN
    SELECT JSON_VALUE(p_body, '$.prices' ERROR ON ERROR),
           JSON_VALUE(p_body, '$.question' ERROR ON ERROR),
           JSON_VALUE(p_body, '$.history' RETURNING NUMBER ERROR ON ERROR)
      INTO l_named, l_question, l_history FROM dual;
    IF l_named != p_file OR l_history IS NULL OR l_history NOT BETWEEN 0 AND c_shuffles
       OR l_history != TRUNC(l_history) THEN
      RAISE_APPLICATION_ERROR(-20014, 'results for other prices or no real history');
    END IF;
    INSERT INTO reporting.sweep_results (prices_file, history, variant_id, score, annual_return, max_drawdown, trades)
      SELECT p_file, l_history, qv.variant_id, r.score, r.annual_return, r.max_drawdown, r.trades
        FROM JSON_TABLE(p_body, '$.results[*]' ERROR ON ERROR COLUMNS (
               gate_days NUMBER PATH '$[0]', regime NUMBER PATH '$[1]', lookback NUMBER PATH '$[2]',
               skip NUMBER PATH '$[3]', momentum_weight NUMBER PATH '$[4]', max_correlation NUMBER PATH '$[5]',
               stop NUMBER PATH '$[6]', trailing NUMBER PATH '$[7]', risk NUMBER PATH '$[8]',
               review_days NUMBER PATH '$[9]', score BINARY_DOUBLE PATH '$[10]',
               annual_return BINARY_DOUBLE PATH '$[11]', max_drawdown BINARY_DOUBLE PATH '$[12]',
               trades NUMBER PATH '$[13]')) r
        JOIN reporting.sweep_variants v
          ON v.gate_days = r.gate_days AND v.regime = r.regime AND v.lookback = r.lookback AND v.skip = r.skip
         AND v.momentum_weight = r.momentum_weight AND v.max_correlation = r.max_correlation AND v.stop = r.stop
         AND v.trailing = r.trailing AND v.risk = r.risk AND v.review_days = r.review_days
        JOIN reporting.sweep_question_variants qv ON qv.variant_id = v.variant_id AND qv.question_id = l_question
       WHERE NOT EXISTS (SELECT 1 FROM reporting.sweep_results o
                          WHERE o.prices_file = p_file AND o.history = l_history AND o.variant_id = v.variant_id);
    IF l_history = 0 THEN
      INSERT INTO reporting.sweep_results (prices_file, history, variant_id, score, annual_return, max_drawdown, trades)
        SELECT p_file, 0, 0, m.score, m.annual_return, m.max_drawdown, m.trades
          FROM JSON_TABLE(p_body, '$.market' ERROR ON ERROR COLUMNS (
                 score BINARY_DOUBLE PATH '$[0]', annual_return BINARY_DOUBLE PATH '$[1]',
                 max_drawdown BINARY_DOUBLE PATH '$[2]', trades NUMBER PATH '$[3]')) m
         WHERE m.score IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM reporting.sweep_results o
                            WHERE o.prices_file = p_file AND o.history = 0 AND o.variant_id = 0);
    END IF;
    SELECT COUNT(*) INTO l_missing FROM reporting.sweep_question_variants qv
     WHERE qv.question_id = l_question
       AND NOT EXISTS (SELECT 1 FROM reporting.sweep_results r
                        WHERE r.prices_file = p_file AND r.history = l_history AND r.variant_id = qv.variant_id);
    IF l_missing = 0 THEN
      UPDATE reporting.sweep_pieces SET finished_at = SYSTIMESTAMP
       WHERE prices_file = p_file AND question_id = l_question AND history = l_history AND finished_at IS NULL;
    END IF;
  END;

  PROCEDURE load_watchman IS
    c_uri CONSTANT VARCHAR2(500) := '__RESULTS_URI__';
    l_file VARCHAR2(200); l_stem VARCHAR2(200);
  BEGIN
    l_file := newest_prices;
    IF l_file IS NULL THEN RETURN; END IF;
    l_stem := REPLACE(l_file, '.parquet') || '/';
    add_pieces(l_file);
    FOR o IN (SELECT object_name, checksum FROM TABLE(DBMS_CLOUD.LIST_OBJECTS('OCI$RESOURCE_PRINCIPAL', c_uri || l_stem))) LOOP
      DECLARE
        l_count NUMBER;
      BEGIN
        SELECT COUNT(*) INTO l_count FROM reporting.watchman_loads
         WHERE object_name = l_stem || o.object_name AND checksum = o.checksum;
        IF l_count = 0 THEN
          take_results(l_file, TO_CLOB(DBMS_CLOUD.GET_OBJECT('OCI$RESOURCE_PRINCIPAL', c_uri || l_stem || o.object_name)));
          INSERT INTO reporting.watchman_loads (object_name, checksum) VALUES (l_stem || o.object_name, o.checksum);
          COMMIT;
        END IF;
      END;
    END LOOP;
  END;

  PROCEDURE work(p_minutes NUMBER DEFAULT 55) IS
    l_stop CONSTANT DATE := SYSDATE + p_minutes / 1440;
    l_file VARCHAR2(200); l_read VARCHAR2(200); l_made PLS_INTEGER := -1;
    l_question VARCHAR2(60); l_history PLS_INTEGER; l_missing NUMBER;
    CURSOR c_next IS
      SELECT p.question_id, p.history
        FROM reporting.sweep_pieces p JOIN reporting.sweep_questions q ON q.question_id = p.question_id
       WHERE p.prices_file = l_file AND p.finished_at IS NULL AND q.active = 'Y'
         AND p.added_at < SYSTIMESTAMP - INTERVAL '1' DAY
         AND NOT EXISTS (SELECT 1 FROM reporting.watchman_loads w WHERE w.loaded_at > SYSTIMESTAMP - INTERVAL '1' DAY)
       ORDER BY q.priority, p.history
         FOR UPDATE OF p.finished_at SKIP LOCKED;
    CURSOR c_variants IS
      SELECT v.* FROM reporting.sweep_question_variants qv JOIN reporting.sweep_variants v ON v.variant_id = qv.variant_id
       WHERE qv.question_id = l_question
         AND NOT EXISTS (SELECT 1 FROM reporting.sweep_results r
                          WHERE r.prices_file = l_file AND r.history = l_history AND r.variant_id = v.variant_id);
    TYPE variants IS TABLE OF c_variants%ROWTYPE;
    l_variants variants;
  BEGIN
    l_file := newest_prices;
    IF l_file IS NULL THEN RETURN; END IF;
    check_rules;
    WHILE SYSDATE < l_stop LOOP
      l_file := newest_prices;
      IF l_read IS NULL OR l_read != l_file THEN
        l_read := l_file; read_prices; l_made := -1;
        IF newest_prices != l_file THEN l_read := NULL; CONTINUE; END IF; -- they changed while being read
      END IF;
      add_pieces(l_file);

      OPEN c_next;
      FETCH c_next INTO l_question, l_history;
      IF c_next%NOTFOUND THEN CLOSE c_next; COMMIT; EXIT; END IF; -- every question is answered
      CLOSE c_next; -- the row stays locked until the commit
      OPEN c_variants;
      FETCH c_variants BULK COLLECT INTO l_variants;
      CLOSE c_variants;
      IF l_variants.COUNT > 0 AND l_made != l_history THEN make_history(l_history); l_made := l_history; END IF;
      IF l_variants.COUNT > 0 AND l_history = 0 THEN save(l_file, 0, 0, hold_market()); END IF;
      FOR i IN 1 .. l_variants.COUNT LOOP
        save(l_file, l_history, l_variants(i).variant_id, test(settings(
          l_variants(i).gate_days, l_variants(i).regime, l_variants(i).lookback, l_variants(i).skip,
          l_variants(i).momentum_weight, l_variants(i).max_correlation, l_variants(i).stop, l_variants(i).trailing,
          l_variants(i).risk, l_variants(i).review_days)));
      END LOOP;
      -- Only work with a saved result counts (B134).
      SELECT COUNT(*) INTO l_missing FROM reporting.sweep_question_variants qv
       WHERE qv.question_id = l_question
         AND NOT EXISTS (SELECT 1 FROM reporting.sweep_results r
                          WHERE r.prices_file = l_file AND r.history = l_history AND r.variant_id = qv.variant_id);
      IF l_missing > 0 THEN
        RAISE_APPLICATION_ERROR(-20013, l_question || ', history ' || l_history || ': ' || l_missing || ' results missing');
      END IF;
      UPDATE reporting.sweep_pieces SET finished_at = SYSTIMESTAMP
       WHERE prices_file = l_file AND question_id = l_question AND history = l_history;
      COMMIT;
    END LOOP;
  END;
END;
/

-- Compiled to machine code it runs faster. Where that isn't allowed it works all the same.
BEGIN
  EXECUTE IMMEDIATE 'ALTER PACKAGE reporting.sweeps COMPILE PLSQL_CODE_TYPE = NATIVE PLSQL_OPTIMIZE_LEVEL = 3 REUSE SETTINGS';
EXCEPTION
  WHEN OTHERS THEN EXECUTE IMMEDIATE 'ALTER PACKAGE reporting.sweeps COMPILE';
END;
/

__SWEEP_VIEWS__

-- One worker for each CPU, at most two: each holds the whole price history in memory. LOW lets
-- the reports and the nightly copy go first (B135). Nothing is scheduled unless the rules match
-- backtest.py, and each worker checks again before it starts.
DECLARE
  l_workers NUMBER;
BEGIN
  reporting.sweeps.check_rules;
  SELECT LEAST(TO_NUMBER(value), 2) INTO l_workers FROM v$parameter WHERE name = 'cpu_count';
  DBMS_SCHEDULER.CREATE_JOB(
    job_name        => 'REPORTING.LOAD_QUESTIONS_HOURLY',
    job_type        => 'PLSQL_BLOCK',
    job_action      => 'BEGIN reporting.sweeps.load_questions; END;',
    repeat_interval => 'FREQ=HOURLY;BYMINUTE=55',
    job_class       => 'LOW',
    enabled         => TRUE);
  DBMS_SCHEDULER.CREATE_JOB(
    job_name        => 'REPORTING.LOAD_WATCHMAN_HOURLY',
    job_type        => 'PLSQL_BLOCK',
    job_action      => 'BEGIN reporting.sweeps.load_watchman; END;',
    repeat_interval => 'FREQ=HOURLY;BYMINUTE=40',
    job_class       => 'LOW',
    enabled         => TRUE);
  FOR i IN 1 .. l_workers LOOP
    DBMS_SCHEDULER.CREATE_JOB(
      job_name        => 'REPORTING.SWEEP_' || i,
      job_type        => 'PLSQL_BLOCK',
      job_action      => 'BEGIN reporting.sweeps.work; END;',
      repeat_interval => 'FREQ=MINUTELY;INTERVAL=5',
      job_class       => 'LOW',
      enabled         => TRUE);
  END LOOP;
END;
/

SELECT CASE WHEN p.valid = 2 AND j.jobs >= 2 THEN 'ready' ELSE 'not ready' END AS status, j.jobs - 1 AS sweep_workers
  FROM (SELECT COUNT(*) AS valid FROM all_objects
         WHERE owner = 'REPORTING' AND object_name = 'SWEEPS' AND status = 'VALID') p
 CROSS JOIN (SELECT COUNT(*) AS jobs FROM dba_scheduler_jobs
              WHERE owner = 'REPORTING' AND enabled = 'TRUE'
                AND (job_name LIKE 'SWEEP%' OR job_name = 'LOAD_QUESTIONS_HOURLY')) j;
