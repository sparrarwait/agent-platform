-- What the strategy sweeps found (decisions B135 and B137). scripts/reporting-db.sh runs this as ADMIN
-- inside sweeps.sql for `prices`, and by itself for `app`, which leaves the sweeps running.

-- Every variant on the newest prices, and how many of the 100 shuffles it beats: on each, the
-- bar is the best score of everything tried, whichever question asked for it (B137). The bars are
-- joined, not looked up for each variant: that repeated the whole search for every one, and passed
-- the read-only login's 30 seconds of CPU once enough results were in.
CREATE OR REPLACE VIEW reporting.sweep_scores AS
WITH newest AS (SELECT MAX(object_name) KEEP (DENSE_RANK LAST ORDER BY loaded_at) AS prices_file FROM reporting.price_loads),
     bars AS (SELECT r.history, MAX(r.score) AS bar
                FROM reporting.sweep_results r JOIN newest n ON n.prices_file = r.prices_file
               WHERE r.history > 0 GROUP BY r.history)
SELECT r.variant_id, r.score, r.annual_return, r.max_drawdown, r.trades, COUNT(b.history) AS shuffles_beaten
  FROM reporting.sweep_results r JOIN newest n ON n.prices_file = r.prices_file
  LEFT JOIN bars b ON r.score > b.bar
 WHERE r.history = 0
 GROUP BY r.variant_id, r.score, r.annual_return, r.max_drawdown, r.trades;

-- One row a question: its best variant beside the current rules and holding the market. An
-- answer counts once every shuffle is done, and a variant passes on 95 of them.
CREATE OR REPLACE VIEW reporting.sweep_answers AS
WITH newest AS (SELECT MAX(object_name) KEEP (DENSE_RANK LAST ORDER BY loaded_at) AS prices_file FROM reporting.price_loads),
     done AS (SELECT p.question_id, COUNT(p.finished_at) AS pieces_done
                FROM reporting.sweep_pieces p JOIN newest n ON n.prices_file = p.prices_file GROUP BY p.question_id),
     tried AS (SELECT qv.question_id, qv.current_rules, s.*,
                      ROW_NUMBER() OVER (PARTITION BY qv.question_id ORDER BY s.score DESC, s.variant_id) AS place
                 FROM reporting.sweep_question_variants qv JOIN reporting.sweep_scores s ON s.variant_id = qv.variant_id),
     market AS (SELECT r.score, r.annual_return, r.max_drawdown
                  FROM reporting.sweep_results r JOIN newest n ON n.prices_file = r.prices_file
                 WHERE r.history = 0 AND r.variant_id = 0)
SELECT q.priority, q.question_id, q.question, q.changes, q.changes_when,
       NVL(d.pieces_done, 0) AS pieces_done,
       CASE WHEN d.pieces_done = 101 THEN 'answered' ELSE 'running' END AS status,
       COUNT(t.variant_id) AS variants,
       COUNT(CASE WHEN d.pieces_done = 101 AND t.shuffles_beaten >= 95 THEN 1 END) AS variants_passing,
       MAX(CASE WHEN t.place = 1 THEN t.variant_id END) AS best_variant,
       MAX(CASE WHEN t.place = 1 THEN t.score END) AS best_score,
       MAX(CASE WHEN t.place = 1 THEN t.annual_return END) AS best_return,
       MAX(CASE WHEN t.place = 1 THEN t.max_drawdown END) AS best_drawdown,
       MAX(CASE WHEN t.place = 1 THEN t.shuffles_beaten END) AS best_beats,
       MAX(CASE WHEN t.current_rules = 'Y' THEN t.score END) AS current_score,
       MAX(CASE WHEN t.current_rules = 'Y' THEN t.annual_return END) AS current_return,
       MAX(CASE WHEN t.current_rules = 'Y' THEN t.max_drawdown END) AS current_drawdown,
       (SELECT score FROM market) AS market_score,
       (SELECT annual_return FROM market) AS market_return,
       (SELECT max_drawdown FROM market) AS market_drawdown
  FROM reporting.sweep_questions q
  LEFT JOIN done d ON d.question_id = q.question_id
  LEFT JOIN tried t ON t.question_id = q.question_id
 WHERE q.active = 'Y'
 GROUP BY q.priority, q.question_id, q.question, q.changes, q.changes_when, d.pieces_done;

-- One row for the dashboard and its alerts.
CREATE OR REPLACE VIEW reporting.sweep_status AS
SELECT a.questions, a.answered, a.pieces_left, a.passing,
       (SELECT COUNT(DISTINCT variant_id) FROM reporting.sweep_results WHERE variant_id > 0) AS variants_tried,
       (SELECT NVL(ROUND((CAST(SYS_EXTRACT_UTC(MAX(finished_at)) AS DATE) - DATE '1970-01-01') * 86400), 0)
          FROM reporting.sweep_pieces) AS last_result_epoch
  FROM (SELECT COUNT(*) AS questions, COUNT(CASE WHEN status = 'answered' THEN 1 END) AS answered,
               NVL(SUM(101 - pieces_done), 0) AS pieces_left, NVL(SUM(variants_passing), 0) AS passing
          FROM reporting.sweep_answers) a;

GRANT READ ON reporting.sweep_scores TO reporting_reader;
GRANT READ ON reporting.sweep_answers TO reporting_reader;
GRANT READ ON reporting.sweep_status TO reporting_reader;
CREATE OR REPLACE VIEW reporting.sweep_settings AS SELECT * FROM reporting.sweep_variants;
GRANT READ ON reporting.sweep_settings TO reporting_reader;
