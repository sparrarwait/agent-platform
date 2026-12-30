-- What the reporting app reads (decisions B124, B125 and B176). scripts/reporting-db.sh app fills
-- in __FACTS_URI__ and runs this as ADMIN, after views.sql. Safe to run again: the days stay.

-- The app's own schema. Nobody can sign in as it, and it can only read the views at the end.
CREATE USER IF NOT EXISTS reporting_app NO AUTHENTICATION;
-- Even a permission granted by mistake can't let it change anything.
ALTER USER reporting_app READ ONLY;

CREATE TABLE IF NOT EXISTS reporting.facts_loads (
  object_name VARCHAR2(200) PRIMARY KEY,
  loaded_at   TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
  made_at     TIMESTAMP WITH TIME ZONE NOT NULL,
  commit_id   VARCHAR2(40)  NOT NULL,
  commit_at   TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE TABLE IF NOT EXISTS reporting.facts_agents (
  name             VARCHAR2(40)   PRIMARY KEY,
  place            NUMBER         NOT NULL,
  area             VARCHAR2(40)   NOT NULL,
  permission_level NUMBER(1)      NOT NULL,
  permission       VARCHAR2(40)   NOT NULL,
  status           VARCHAR2(40)   NOT NULL,
  description      VARCHAR2(1000) NOT NULL,
  budget_usd       NUMBER,
  labels           VARCHAR2(400)
);

CREATE TABLE IF NOT EXISTS reporting.facts_strategies (
  id             VARCHAR2(60)   PRIMARY KEY,
  name           VARCHAR2(200)  NOT NULL,
  status         VARCHAR2(20)   NOT NULL,
  since          DATE           NOT NULL,
  scenarios      VARCHAR2(400),
  changes_coming VARCHAR2(400),
  description    VARCHAR2(4000) NOT NULL
);

CREATE TABLE IF NOT EXISTS reporting.facts_changes (
  sha          VARCHAR2(40)  PRIMARY KEY,
  place        NUMBER        NOT NULL,
  changed_at   TIMESTAMP WITH TIME ZONE NOT NULL,
  title        VARCHAR2(400) NOT NULL,
  pull_request NUMBER,
  kind         VARCHAR2(20)  NOT NULL,
  metric       VARCHAR2(200),
  target       VARCHAR2(400)
);

-- The model registry (B216).
CREATE TABLE IF NOT EXISTS reporting.facts_models (
  id      VARCHAR2(40)   PRIMARY KEY,
  place   NUMBER         NOT NULL,
  name    VARCHAR2(400)  NOT NULL,
  runs    VARCHAR2(20)   NOT NULL,
  maker   VARCHAR2(400)  NOT NULL,
  licence VARCHAR2(400)  NOT NULL,
  size_gb NUMBER,
  weights VARCHAR2(200),
  status  VARCHAR2(20)   NOT NULL,
  why     VARCHAR2(1600) NOT NULL,
  checked DATE           NOT NULL
);

CREATE TABLE IF NOT EXISTS reporting.facts_model_tests (
  id        VARCHAR2(40)   PRIMARY KEY,
  place     NUMBER         NOT NULL,
  name      VARCHAR2(400)  NOT NULL,
  made      VARCHAR2(20)   NOT NULL,
  use       VARCHAR2(20)   NOT NULL,
  what      VARCHAR2(1600) NOT NULL,
  origin    VARCHAR2(1600) NOT NULL,
  gap       VARCHAR2(1600) NOT NULL,
  questions VARCHAR2(64)
);

CREATE TABLE IF NOT EXISTS reporting.facts_model_jobs (
  place     NUMBER        PRIMARY KEY,
  agent     VARCHAR2(40)  NOT NULL,
  job       VARCHAR2(400) NOT NULL,
  done_by   VARCHAR2(20)  NOT NULL,
  judgement VARCHAR2(1600),
  test      VARCHAR2(40)
);

CREATE TABLE IF NOT EXISTS reporting.facts_model_agents (
  agent    VARCHAR2(40)   PRIMARY KEY,
  place    NUMBER         NOT NULL,
  standing VARCHAR2(40)   NOT NULL,
  why      VARCHAR2(4000) NOT NULL
);

-- The compliance register (B355).
CREATE TABLE IF NOT EXISTS reporting.facts_compliance_standards (
  id             VARCHAR2(40)   PRIMARY KEY,
  place          NUMBER         NOT NULL,
  name           VARCHAR2(200)  NOT NULL,
  about          VARCHAR2(400),
  met            NUMBER         NOT NULL,
  partly         NUMBER         NOT NULL,
  not_met        NUMBER         NOT NULL,
  you_check      NUMBER         NOT NULL,
  inherited      NUMBER         NOT NULL,
  not_applicable NUMBER         NOT NULL,
  not_running    NUMBER         NOT NULL
);

CREATE TABLE IF NOT EXISTS reporting.facts_compliance_items (
  place    NUMBER         PRIMARY KEY,
  kind     VARCHAR2(10)   NOT NULL,
  theme    VARCHAR2(100),
  why      VARCHAR2(400),
  status   VARCHAR2(20)   NOT NULL,
  what     VARCHAR2(1000) NOT NULL,
  controls VARCHAR2(400)  NOT NULL
);

-- These two only ever gain days: Prometheus forgets after 30.
CREATE TABLE IF NOT EXISTS reporting.facts_utilisation (
  day     DATE         NOT NULL,
  host    VARCHAR2(40) NOT NULL,
  what    VARCHAR2(40) NOT NULL,
  unit    VARCHAR2(10) NOT NULL,
  average NUMBER       NOT NULL,
  peak    NUMBER       NOT NULL,
  PRIMARY KEY (day, host, what)
);

CREATE TABLE IF NOT EXISTS reporting.facts_jobs (
  day         DATE          NOT NULL,
  job         VARCHAR2(100) NOT NULL,
  finished_at TIMESTAMP WITH TIME ZONE,
  PRIMARY KEY (day, job)
);

-- The strategy tests' answers as they were at the last hourly run: working them out live is slow
-- for a page once there are many.
CREATE TABLE IF NOT EXISTS reporting.facts_sweeps (
  priority         NUMBER,
  question         VARCHAR2(4000),
  status           VARCHAR2(20),
  pieces_done      NUMBER,
  variants         NUMBER,
  variants_passing NUMBER,
  best_return      NUMBER,
  current_return   NUMBER,
  market_return    NUMBER,
  best_drawdown    NUMBER,
  variants_tried   NUMBER
);

-- All or nothing: a file that is missing a part, or holds a value that doesn't fit, changes nothing.
CREATE OR REPLACE PROCEDURE reporting.take_facts(p_name VARCHAR2, p_facts CLOB) AUTHID DEFINER AS
  c_time CONSTANT VARCHAR2(40) := 'YYYY-MM-DD"T"HH24:MI:SS"Z"';
  l_missing NUMBER;
BEGIN
  SELECT COUNT(*) INTO l_missing FROM dual
   WHERE NOT JSON_EXISTS(p_facts, '$.agents[*]') OR NOT JSON_EXISTS(p_facts, '$.changes[*]')
      OR NOT JSON_EXISTS(p_facts, '$.strategies') OR NOT JSON_EXISTS(p_facts, '$.utilisation')
      OR NOT JSON_EXISTS(p_facts, '$.jobs');
  IF l_missing > 0 THEN
    RAISE_APPLICATION_ERROR(-20020, p_name || ' is not a complete set of facts');
  END IF;

  DELETE FROM reporting.facts_agents;
  INSERT INTO reporting.facts_agents (name, place, area, permission_level, permission, status, description, budget_usd, labels)
    SELECT name, place, area, permission_level, permission, status, description, budget_usd, labels
      FROM JSON_TABLE(p_facts, '$.agents[*]' ERROR ON ERROR COLUMNS (
        place FOR ORDINALITY, name VARCHAR2(40) PATH '$.name', area VARCHAR2(40) PATH '$.area',
        permission_level NUMBER PATH '$.permission_level', permission VARCHAR2(40) PATH '$.permission',
        status VARCHAR2(40) PATH '$.status', description VARCHAR2(1000) PATH '$.description',
        budget_usd NUMBER PATH '$.budget_usd', labels VARCHAR2(400) PATH '$.labels'));

  -- Facts sent before the registry existed have none of these four, which leaves the tables empty.
  DELETE FROM reporting.facts_models;
  INSERT INTO reporting.facts_models (id, place, name, runs, maker, licence, size_gb, weights, status, why, checked)
    SELECT id, place, name, runs, maker, licence, size_gb, weights, status, why, TO_DATE(checked, 'YYYY-MM-DD')
      FROM JSON_TABLE(p_facts, '$.models[*]' ERROR ON ERROR COLUMNS (
        place FOR ORDINALITY, id VARCHAR2(40) PATH '$.id', name VARCHAR2(400) PATH '$.name',
        runs VARCHAR2(20) PATH '$.runs', maker VARCHAR2(400) PATH '$.maker', licence VARCHAR2(400) PATH '$.licence',
        size_gb NUMBER PATH '$.size_gb', weights VARCHAR2(200) PATH '$.weights', status VARCHAR2(20) PATH '$.status',
        why VARCHAR2(1600) PATH '$.why', checked VARCHAR2(10) PATH '$.checked'));

  DELETE FROM reporting.facts_model_tests;
  INSERT INTO reporting.facts_model_tests (id, place, name, made, use, what, origin, gap, questions)
    SELECT id, place, name, made, use, what, origin, gap, questions
      FROM JSON_TABLE(p_facts, '$.model_tests[*]' ERROR ON ERROR COLUMNS (
        place FOR ORDINALITY, id VARCHAR2(40) PATH '$.id', name VARCHAR2(400) PATH '$.name',
        made VARCHAR2(20) PATH '$.from', use VARCHAR2(20) PATH '$.use', what VARCHAR2(1600) PATH '$.what',
        origin VARCHAR2(1600) PATH '$.origin', gap VARCHAR2(1600) PATH '$.gap', questions VARCHAR2(64) PATH '$.questions'));

  DELETE FROM reporting.facts_model_jobs;
  INSERT INTO reporting.facts_model_jobs (place, agent, job, done_by, judgement, test)
    SELECT place, agent, job, done_by, judgement, test
      FROM JSON_TABLE(p_facts, '$.model_jobs[*]' ERROR ON ERROR COLUMNS (
        place FOR ORDINALITY, agent VARCHAR2(40) PATH '$.agent', job VARCHAR2(400) PATH '$.job',
        done_by VARCHAR2(20) PATH '$.by', judgement VARCHAR2(1600) PATH '$.judgement', test VARCHAR2(40) PATH '$.test'));

  DELETE FROM reporting.facts_model_agents;
  INSERT INTO reporting.facts_model_agents (agent, place, standing, why)
    SELECT agent, place, standing, why
      FROM JSON_TABLE(p_facts, '$.model_agents[*]' ERROR ON ERROR COLUMNS (
        place FOR ORDINALITY, agent VARCHAR2(40) PATH '$.agent', standing VARCHAR2(40) PATH '$.standing',
        why VARCHAR2(4000) PATH '$.why'));

  -- As with the models: facts sent before B355 have neither, which leaves the page empty.
  DELETE FROM reporting.facts_compliance_standards;
  INSERT INTO reporting.facts_compliance_standards (id, place, name, about, met, partly, not_met, you_check,
                                                    inherited, not_applicable, not_running)
    SELECT id, place, name, about, met, partly, not_met, you_check, inherited, not_applicable, not_running
      FROM JSON_TABLE(p_facts, '$.compliance_standards[*]' ERROR ON ERROR COLUMNS (
        id VARCHAR2(40) PATH '$.id', place NUMBER PATH '$.place', name VARCHAR2(200) PATH '$.name',
        about VARCHAR2(400) PATH '$.about', met NUMBER PATH '$.met', partly NUMBER PATH '$.partly',
        not_met NUMBER PATH '$.not_met', you_check NUMBER PATH '$.you_check', inherited NUMBER PATH '$.inherited',
        not_applicable NUMBER PATH '$.not_applicable', not_running NUMBER PATH '$.not_running'));

  DELETE FROM reporting.facts_compliance_items;
  INSERT INTO reporting.facts_compliance_items (place, kind, theme, why, status, what, controls)
    SELECT place, kind, theme, why, status, what, controls
      FROM JSON_TABLE(p_facts, '$.compliance_items[*]' ERROR ON ERROR COLUMNS (
        place NUMBER PATH '$.place', kind VARCHAR2(10) PATH '$.kind', theme VARCHAR2(100) PATH '$.theme',
        why VARCHAR2(400) PATH '$.why', status VARCHAR2(20) PATH '$.status', what VARCHAR2(1000) PATH '$.what',
        controls VARCHAR2(400) PATH '$.controls'));

  DELETE FROM reporting.facts_strategies;
  INSERT INTO reporting.facts_strategies (id, name, status, since, scenarios, changes_coming, description)
    SELECT id, name, status, TO_DATE(since, 'YYYY-MM-DD'), scenarios, changes_coming, description
      FROM JSON_TABLE(p_facts, '$.strategies[*]' ERROR ON ERROR COLUMNS (
        id VARCHAR2(60) PATH '$.id', name VARCHAR2(200) PATH '$.name', status VARCHAR2(20) PATH '$.status',
        since VARCHAR2(10) PATH '$.since', scenarios VARCHAR2(400) PATH '$.scenarios',
        changes_coming VARCHAR2(400) PATH '$.changes_coming', description VARCHAR2(4000) PATH '$.description'));

  DELETE FROM reporting.facts_changes;
  INSERT INTO reporting.facts_changes (sha, place, changed_at, title, pull_request, kind, metric, target)
    SELECT sha, place, FROM_TZ(TO_TIMESTAMP(changed_at, c_time), 'UTC'),
           title, pull_request, kind, metric, target
      FROM JSON_TABLE(p_facts, '$.changes[*]' ERROR ON ERROR COLUMNS (
        place FOR ORDINALITY, sha VARCHAR2(40) PATH '$.sha', changed_at VARCHAR2(30) PATH '$.at',
        title VARCHAR2(400) PATH '$.title', pull_request NUMBER PATH '$.pull_request',
        kind VARCHAR2(20) PATH '$.kind', metric VARCHAR2(200) PATH '$.metric', target VARCHAR2(400) PATH '$.target'));

  MERGE INTO reporting.facts_utilisation t
  USING (SELECT TO_DATE(day, 'YYYY-MM-DD') AS day, host, what, unit, average, peak
           FROM JSON_TABLE(p_facts, '$.utilisation[*]' ERROR ON ERROR COLUMNS (
             day VARCHAR2(10) PATH '$.day', host VARCHAR2(40) PATH '$.host', what VARCHAR2(40) PATH '$.what',
             unit VARCHAR2(10) PATH '$.unit', average NUMBER PATH '$.average', peak NUMBER PATH '$.peak'))) s
     ON (t.day = s.day AND t.host = s.host AND t.what = s.what)
   WHEN MATCHED THEN UPDATE SET t.unit = s.unit, t.average = s.average, t.peak = s.peak
   WHEN NOT MATCHED THEN INSERT (day, host, what, unit, average, peak)
        VALUES (s.day, s.host, s.what, s.unit, s.average, s.peak);

  MERGE INTO reporting.facts_jobs t
  USING (SELECT TO_DATE(day, 'YYYY-MM-DD') AS day, job,
                FROM_TZ(TO_TIMESTAMP(finished_at, c_time), 'UTC') AS finished_at
           FROM JSON_TABLE(p_facts, '$.jobs[*]' ERROR ON ERROR COLUMNS (
             day VARCHAR2(10) PATH '$.day', job VARCHAR2(100) PATH '$.job',
             finished_at VARCHAR2(30) PATH '$.finished_at'))) s
     ON (t.day = s.day AND t.job = s.job)
   WHEN MATCHED THEN UPDATE SET t.finished_at = s.finished_at
   WHEN NOT MATCHED THEN INSERT (day, job, finished_at) VALUES (s.day, s.job, s.finished_at);

  INSERT INTO reporting.facts_loads (object_name, made_at, commit_id, commit_at)
    VALUES (p_name, FROM_TZ(TO_TIMESTAMP(JSON_VALUE(p_facts, '$.made_at' ERROR ON ERROR), c_time), 'UTC'),
            JSON_VALUE(p_facts, '$.commit' ERROR ON ERROR),
            FROM_TZ(TO_TIMESTAMP(JSON_VALUE(p_facts, '$.commit_at' ERROR ON ERROR), c_time), 'UTC'));
  COMMIT;
EXCEPTION
  WHEN OTHERS THEN
    ROLLBACK;
    RAISE;
END;
/

CREATE OR REPLACE PROCEDURE reporting.load_facts AUTHID DEFINER AS
  c_uri   CONSTANT VARCHAR2(500) := '__FACTS_URI__';
  l_name  VARCHAR2(200);
  l_count NUMBER;
BEGIN
  SELECT MAX(REGEXP_SUBSTR(object_name, '\d{8}T\d{6}Z\.json$')) INTO l_name
    FROM TABLE(DBMS_CLOUD.LIST_OBJECTS('OCI$RESOURCE_PRINCIPAL', c_uri));
  IF l_name IS NULL THEN
    RETURN;
  END IF;
  SELECT COUNT(*) INTO l_count FROM reporting.facts_loads WHERE object_name = l_name;
  IF l_count = 0 THEN
    reporting.take_facts(l_name, TO_CLOB(DBMS_CLOUD.GET_OBJECT('OCI$RESOURCE_PRINCIPAL', c_uri || l_name)));
  END IF;
END;
/

CREATE OR REPLACE PROCEDURE reporting.copy_sweeps AUTHID DEFINER AS
BEGIN
  DELETE FROM reporting.facts_sweeps;
  INSERT INTO reporting.facts_sweeps (priority, question, status, pieces_done, variants, variants_passing,
                                      best_return, current_return, market_return, best_drawdown, variants_tried)
    SELECT priority, question, status, pieces_done, variants, variants_passing,
           best_return, current_return, market_return, best_drawdown,
           (SELECT COUNT(DISTINCT variant_id) FROM reporting.sweep_results WHERE variant_id > 0)
      FROM reporting.sweep_answers;
  COMMIT;
EXCEPTION
  WHEN OTHERS THEN
    ROLLBACK;
    RAISE;
END;
/

BEGIN
  DBMS_SCHEDULER.DROP_JOB('REPORTING.LOAD_FACTS_HOURLY');
EXCEPTION
  WHEN OTHERS THEN
    IF SQLCODE != -27475 THEN RAISE; END IF; -- there was no job to replace
END;
/
BEGIN
  DBMS_SCHEDULER.CREATE_JOB(
    job_name        => 'REPORTING.LOAD_FACTS_HOURLY',
    job_type        => 'PLSQL_BLOCK',
    job_action      => 'BEGIN reporting.copy_sweeps; reporting.load_facts; END;',
    -- After the journal, prices and questions, which load from 40 to 55 minutes past.
    repeat_interval => 'FREQ=HOURLY;BYMINUTE=5',
    job_class       => 'LOW',
    enabled         => TRUE);
  -- And once now, in the background.
  DBMS_SCHEDULER.RUN_JOB('REPORTING.LOAD_FACTS_HOURLY', use_current_session => FALSE);
END;
/

-- The views: everything the app can see. Times are shown as they were in London.

CREATE OR REPLACE VIEW reporting.app_freshness AS
SELECT (SELECT TO_CHAR(MAX(loaded_at) AT TIME ZONE 'Europe/London', 'DD Mon YYYY, HH24:MI') FROM reporting.feed_loads) AS journal_copied,
       (SELECT TO_CHAR(MAX(made_at) AT TIME ZONE 'Europe/London', 'DD Mon YYYY, HH24:MI') FROM reporting.facts_loads) AS facts_made,
       (SELECT TO_CHAR(MAX(commit_at) KEEP (DENSE_RANK LAST ORDER BY made_at) AT TIME ZONE 'Europe/London', 'DD Mon YYYY, HH24:MI')
          FROM reporting.facts_loads) AS version_from,
       (SELECT CASE WHEN MAX(made_at) > SYSTIMESTAMP - INTERVAL '36' HOUR THEN 'N' ELSE 'Y' END FROM reporting.facts_loads) AS is_old
  FROM dual;

CREATE OR REPLACE VIEW reporting.app_agents AS
SELECT a.place, INITCAP(REPLACE(a.name, '-', ' ')) AS agent, UPPER(SUBSTR(a.area, 1, 1)) || REPLACE(SUBSTR(a.area, 2), '-', ' ') AS area,
       a.permission_level, a.permission_level || ' ' || a.permission AS permission,
       UPPER(SUBSTR(a.status, 1, 1)) || SUBSTR(a.status, 2) AS status, a.description, a.budget_usd, a.labels,
       e.actions_30_days, TO_CHAR(e.last_at AT TIME ZONE 'Europe/London', 'DD Mon YYYY, HH24:MI') AS last_seen
  FROM reporting.facts_agents a
  LEFT JOIN (SELECT actor, MAX(at) AS last_at, COUNT(CASE WHEN at > SYSTIMESTAMP - INTERVAL '30' DAY THEN 1 END) AS actions_30_days
               FROM (SELECT actor, TO_TIMESTAMP_TZ(event_at, 'YYYY-MM-DD"T"HH24:MI:SS.FFTZH:TZM') AS at FROM reporting.journal_events
                      WHERE actor LIKE 'spiffe://platform/agent/%')
              GROUP BY actor) e
    ON e.actor = 'spiffe://platform/agent/' || a.name;

-- The model registry (B216). A model's scores are what the journal says it scored, and nothing else:
-- the newest run of each model on each version of a test.
CREATE OR REPLACE VIEW reporting.app_model_scores AS
WITH runs AS (
  SELECT NVL(JSON_VALUE(payload, '$.test'), 'short-questions') AS test, JSON_VALUE(payload, '$.model') AS weights, JSON_VALUE(payload, '$.suite_sha256') AS questions,
         JSON_VALUE(payload, '$.summary.passed' RETURNING NUMBER) AS passed, JSON_VALUE(payload, '$.summary.total' RETURNING NUMBER) AS total,
         JSON_VALUE(payload, '$.summary.tokens_per_s' RETURNING NUMBER) AS speed,
         JSON_VALUE(payload, '$.summary.latency_p50_s' RETURNING NUMBER) AS seconds, seq, event_at
    FROM reporting.journal_events WHERE kind = 'model.eval'
  UNION ALL
  SELECT JSON_VALUE(payload, '$.agent') || '-days', JSON_VALUE(payload, '$.model'), NULL,
         JSON_VALUE(payload, '$.passed' RETURNING NUMBER), JSON_VALUE(payload, '$.total' RETURNING NUMBER), NULL,
         (SELECT MEDIAN(c.seconds) FROM JSON_TABLE(payload, '$.cases[*]' COLUMNS (seconds NUMBER PATH '$.seconds')) c), seq, event_at
    FROM reporting.journal_events WHERE kind = 'agent.eval'
  UNION ALL
  -- Claude is asked one case at a time (B174), so its score is its newest answer to each.
  SELECT 'ops-days', weights, NULL, COUNT(CASE WHEN wrong = 0 THEN 1 END), COUNT(*), NULL, MEDIAN(seconds), MAX(seq), MAX(event_at)
    FROM (SELECT JSON_VALUE(payload, '$.model') AS weights, JSON_VALUE(payload, '$.failed.size()' RETURNING NUMBER) AS wrong,
                 JSON_VALUE(payload, '$.seconds' RETURNING NUMBER) AS seconds, seq, event_at,
                 ROW_NUMBER() OVER (PARTITION BY JSON_VALUE(payload, '$.model'), JSON_VALUE(payload, '$.case') ORDER BY seq DESC) AS newest
            FROM reporting.journal_events WHERE kind = 'ops.eval')
   WHERE newest = 1
   GROUP BY weights),
newest AS (
  SELECT r.*, ROW_NUMBER() OVER (PARTITION BY test, weights, questions ORDER BY seq DESC) AS place FROM runs r)
SELECT NVL(m.name, n.weights) AS model, NVL(t.name, n.test) AS test, n.passed || ' of ' || n.total AS score,
       ROUND(n.seconds, 1) AS seconds_to_answer, n.speed AS tokens_a_second, m.size_gb, m.id AS model_id, NVL(t.place, 999) AS test_place, n.seq,
       -- Best first (B219): the score, then the time to answer, then the size. Scores on older questions don't compare, so they go last.
       ROW_NUMBER() OVER (PARTITION BY n.test ORDER BY CASE WHEN n.questions != t.questions THEN 1 ELSE 0 END,
                          n.passed / NULLIF(n.total, 0) DESC NULLS LAST, n.seconds NULLS LAST, m.size_gb NULLS LAST, n.seq DESC) AS best,
       TO_CHAR(TO_TIMESTAMP_TZ(n.event_at, 'YYYY-MM-DD"T"HH24:MI:SS.FFTZH:TZM') AT TIME ZONE 'Europe/London', 'DD Mon YYYY, HH24:MI') AS ran_at,
       CASE WHEN n.questions != t.questions THEN 'Older questions, so it doesn''t compare with later scores' END AS note
  FROM newest n
  LEFT JOIN reporting.facts_models m ON m.weights = n.weights
  LEFT JOIN reporting.facts_model_tests t ON t.id = n.test
 WHERE n.place = 1;

CREATE OR REPLACE VIEW reporting.app_models AS
SELECT m.place, m.name AS model, CASE m.runs WHEN 'mac' THEN 'The Mac' ELSE 'Claude' END AS runs, m.maker, m.licence,
       CASE WHEN m.size_gb IS NOT NULL THEN TO_CHAR(m.size_gb, 'FM990D0') || ' GB' END AS download,
       UPPER(SUBSTR(m.status, 1, 1)) || SUBSTR(m.status, 2) AS status, m.why, TO_CHAR(m.checked, 'DD Mon YYYY') AS checked,
       CASE WHEN EXISTS (SELECT 1 FROM reporting.app_model_scores s WHERE s.model_id = m.id) THEN 'Yes' ELSE 'Not tested' END AS tested
  FROM reporting.facts_models m;

CREATE OR REPLACE VIEW reporting.app_model_tests AS
SELECT place, name AS test, CASE made WHEN 'ours' THEN 'Ours' ELSE 'Outside' END AS made,
       CASE use WHEN 'using' THEN 'In use' WHEN 'planned' THEN 'Agreed, not built' ELSE 'Not for us yet' END AS use, what, origin, gap
  FROM reporting.facts_model_tests;

-- The model scout's newest report (B218): every model that passed the checks, then the new tests it chose.
CREATE OR REPLACE VIEW reporting.app_model_found AS
WITH reports AS (
  SELECT seq, payload, TO_CHAR(TO_TIMESTAMP_TZ(event_at, 'YYYY-MM-DD"T"HH24:MI:SS.FFTZH:TZM') AT TIME ZONE 'Europe/London', 'DD Mon YYYY') AS looked_on
    FROM reporting.journal_events WHERE kind = 'model_scout.report'),
-- Every model any report found, as last seen, until the register has it: the scout can't write there.
seen AS (
  SELECT m.n, m.model, m.size_gb, m.licence, m.experimental, m.about, m.picked, m.why, r.seq, r.looked_on,
         ROW_NUMBER() OVER (PARTITION BY m.model ORDER BY r.seq DESC) AS latest
    FROM reports r, JSON_TABLE(r.payload, '$.candidates[*]' COLUMNS (n FOR ORDINALITY, model VARCHAR2(200) PATH '$.model', size_gb NUMBER PATH '$.size_gb',
         licence VARCHAR2(60) PATH '$.licence', experimental VARCHAR2(5) PATH '$.experimental', about VARCHAR2(1000) PATH '$.about',
         picked VARCHAR2(5) PATH '$.picked', why VARCHAR2(1000) PATH '$.why')) m),
waiting AS (
  SELECT s.*, ROW_NUMBER() OVER (ORDER BY CASE s.picked WHEN 'true' THEN 0 ELSE 1 END, s.seq DESC, s.n) AS spot
    FROM seen s
   WHERE s.latest = 1 AND NOT EXISTS (SELECT 1 FROM reporting.facts_models f WHERE LOWER(f.weights) = LOWER(s.model)))
SELECT w.spot AS place, w.model AS found, 'Model' AS kind,
       CASE w.picked WHEN 'true' THEN 'Yes' ELSE 'No' END AS suggested,
       TO_CHAR(w.size_gb, 'FM990D0') || ' GB, ' || w.licence || CASE w.experimental WHEN 'true' THEN ', early support in our software' END AS facts,
       TRIM(w.about || ' ' || w.why) AS about, w.looked_on
  FROM waiting w
UNION ALL
SELECT 100000 + t.n, t.line, 'Test', 'Yes', NULL, NULL, r.looked_on
  FROM (SELECT * FROM reports ORDER BY seq DESC FETCH FIRST 1 ROW ONLY) r,
       JSON_TABLE(r.payload, '$.tests[*]' COLUMNS (n FOR ORDINALITY, line VARCHAR2(500) PATH '$.line', picked VARCHAR2(5) PATH '$.picked')) t
 WHERE t.picked = 'true';

CREATE OR REPLACE VIEW reporting.app_model_jobs AS
SELECT j.place, INITCAP(REPLACE(j.agent, '-', ' ')) AS agent, j.job, CASE j.done_by WHEN 'claude' THEN 'Claude' ELSE 'The Mac' END AS done_by,
       j.judgement, NVL(t.name, 'No test yet') AS test
  FROM reporting.facts_model_jobs j
  LEFT JOIN reporting.facts_model_tests t ON t.id = j.test;

CREATE OR REPLACE VIEW reporting.app_model_agents AS
SELECT place, INITCAP(REPLACE(agent, '-', ' ')) AS agent, standing, why FROM reporting.facts_model_agents;

-- Compliance (B355). "Applies" leaves out what Oracle meets and what doesn't apply here.
CREATE OR REPLACE VIEW reporting.app_compliance_standards AS
SELECT place, name, about, met, partly, not_met, you_check, inherited, not_applicable, not_running,
       met || ' of ' || (met + partly + not_met + you_check) AS met_of_applies
  FROM reporting.facts_compliance_standards;

CREATE OR REPLACE VIEW reporting.app_compliance_headlines AS
SELECT c.place, c.label, c.value, c.note
  FROM (SELECT SUM(met) AS met, SUM(partly) AS partly, SUM(not_met) AS not_met, SUM(you_check) AS you_check,
               SUM(inherited) AS inherited, SUM(not_applicable) AS not_applicable, SUM(not_running) AS not_running,
               COUNT(*) AS standards
          FROM reporting.facts_compliance_standards) t
 CROSS APPLY (
   SELECT 1 AS place, 'Met' AS label, TO_CHAR(t.met) AS value,
          'Of ' || (t.met + t.partly + t.not_met + t.you_check) || ' that apply. ' || t.not_running || ' are built but not all running yet' AS note
     FROM dual
   UNION ALL SELECT 2, 'Partly met', TO_CHAR(t.partly), 'Some of it is proven; the list below says what is missing' FROM dual
   UNION ALL SELECT 3, 'Not met', TO_CHAR(t.not_met), 'Nothing meets these yet' FROM dual
   UNION ALL SELECT 4, 'For you to check', TO_CHAR(t.you_check),
          'Only a person can. Oracle meets ' || t.inherited || ' more, and ' || t.not_applicable || ' do not apply here' FROM dual
 ) c
 WHERE t.standards > 0;

-- Each heading and its reason are on the first row of its group only.
CREATE OR REPLACE VIEW reporting.app_compliance_gaps AS
SELECT place,
       CASE WHEN LAG(theme) OVER (ORDER BY place) = theme THEN NULL ELSE theme END AS area,
       CASE WHEN LAG(theme) OVER (ORDER BY place) = theme THEN NULL ELSE why END AS why,
       status, what, controls
  FROM reporting.facts_compliance_items
 WHERE kind = 'open'
-- With no figures, say so: an empty list would read as everything being met.
UNION ALL
SELECT 0, NULL, NULL, NULL, 'No figures yet. They arrive with the next nightly copy.', NULL
  FROM dual WHERE NOT EXISTS (SELECT 1 FROM reporting.facts_compliance_standards);

CREATE OR REPLACE VIEW reporting.app_compliance_checks AS
SELECT place, what, controls FROM reporting.facts_compliance_items WHERE kind = 'check'
UNION ALL
SELECT 0, 'No figures yet. They arrive with the next nightly copy.', NULL
  FROM dual WHERE NOT EXISTS (SELECT 1 FROM reporting.facts_compliance_standards);

CREATE OR REPLACE VIEW reporting.app_strategies AS
SELECT id, name, UPPER(SUBSTR(status, 1, 1)) || SUBSTR(status, 2) AS status, since, scenarios, changes_coming, description,
       CASE WHEN changes_coming IS NOT NULL THEN 'A change to these rules is agreed but not built yet (' || changes_coming || ').' END AS change_note
  FROM reporting.facts_strategies;

CREATE OR REPLACE VIEW reporting.app_changes AS
SELECT place, TRUNC(CAST(changed_at AT TIME ZONE 'Europe/London' AS DATE)) AS day,
       TRUNC(CAST(changed_at AT TIME ZONE 'Europe/London' AS DATE), 'IW') AS week,
       TO_CHAR(changed_at AT TIME ZONE 'Europe/London', 'DD Mon YYYY, HH24:MI') AS changed_at,
       title, pull_request, UPPER(SUBSTR(kind, 1, 1)) || SUBSTR(kind, 2) AS kind, metric, target
  FROM reporting.facts_changes;

-- Against the targets in B108 and B134. A target is for CPU averaged over the day.
CREATE OR REPLACE VIEW reporting.app_utilisation AS
SELECT day, host, what, unit, average, peak,
       CASE unit WHEN '$' THEN '$' || TO_CHAR(average, 'FM9990D00') ELSE TO_CHAR(average, 'FM99990D0') || REPLACE(' ' || unit, ' %', '%') END AS average_shown,
       CASE unit WHEN '$' THEN '$' || TO_CHAR(peak, 'FM9990D00') ELSE TO_CHAR(peak, 'FM99990D0') || REPLACE(' ' || unit, ' %', '%') END AS peak_shown,
       CASE WHEN what != 'CPU' THEN NULL WHEN host = 'Mac' THEN '50 to 60%' WHEN host = 'Database' THEN '80% or more' END AS target,
       CASE WHEN what != 'CPU' OR host = 'Watchman' THEN NULL
            WHEN host = 'Mac' AND average > 60 THEN 'Above'
            WHEN host = 'Mac' AND average >= 50 THEN 'On target'
            WHEN host = 'Database' AND average >= 80 THEN 'On target'
            ELSE 'Below' END AS against_target
  FROM reporting.facts_utilisation;

CREATE OR REPLACE VIEW reporting.app_jobs AS
SELECT day, job, TO_CHAR(finished_at AT TIME ZONE 'Europe/London', 'HH24:MI') AS last_worked,
       CASE WHEN finished_at IS NULL THEN 'No success seen' ELSE 'Worked' END AS outcome
  FROM reporting.facts_jobs;

-- Every run of the investment engine (B131) and every reconciliation (B130).
CREATE OR REPLACE VIEW reporting.app_investment_runs AS
SELECT seq, TO_CHAR(TO_TIMESTAMP_TZ(event_at, 'YYYY-MM-DD"T"HH24:MI:SS.FFTZH:TZM') AT TIME ZONE 'Europe/London', 'DD Mon YYYY, HH24:MI') AS ran_at,
       INITCAP(JSON_VALUE(payload, '$.venue')) AS venue,
       NVL((SELECT s.name FROM reporting.facts_strategies s WHERE s.id = JSON_VALUE(payload, '$.strategy')), JSON_VALUE(payload, '$.strategy')) AS strategy,
       CASE JSON_VALUE(payload, '$.outcome') WHEN 'ok' THEN 'Clean' ELSE 'Stopped' END AS outcome,
       JSON_VALUE(payload, '$.reason') AS reason, JSON_VALUE(payload, '$.orders.size()' RETURNING NUMBER) AS orders
  FROM reporting.journal_events
 WHERE kind = 'investment.run';

-- Counted as B160 does: UK days with a clean check since the last mismatch. Seven come before any
-- strategy may trade, even with pretend money. A day with no check neither counts nor resets it.
CREATE OR REPLACE VIEW reporting.app_clean_days AS
WITH checks AS (
  SELECT seq, kind, TRUNC(CAST(TO_TIMESTAMP_TZ(event_at, 'YYYY-MM-DD"T"HH24:MI:SS.FFTZH:TZM') AT TIME ZONE 'Europe/London' AS DATE)) AS day
    FROM reporting.journal_events
   WHERE kind IN ('reconcile.clean', 'reconcile.halted') AND JSON_VALUE(payload, '$.book') = 'demo')
SELECT COUNT(DISTINCT CASE WHEN seq > (SELECT NVL(MAX(seq), 0) FROM checks WHERE kind = 'reconcile.halted') THEN day END) AS clean_days,
       MAX(CASE WHEN kind = 'reconcile.clean' THEN day END) AS last_clean_day
  FROM checks;

CREATE OR REPLACE VIEW reporting.app_sweeps AS
SELECT priority, question, UPPER(SUBSTR(status, 1, 1)) || SUBSTR(status, 2) AS status, ROUND(100 * pieces_done / 101) AS percent_done, variants,
       CASE WHEN status = 'answered' THEN variants_passing END AS beat_luck,
       ROUND(100 * best_return, 1) AS best_return, ROUND(100 * current_return, 1) AS current_return,
       ROUND(100 * market_return, 1) AS market_return, ROUND(100 * best_drawdown, 1) AS best_drawdown
  FROM reporting.facts_sweeps;

-- The home page: one line for each thing worth knowing first.
CREATE OR REPLACE VIEW reporting.app_headlines AS
SELECT 1 AS place, 'Agents' AS label, TO_CHAR(COUNT(CASE WHEN status = 'Live' THEN 1 END)) || ' live' AS value,
       COUNT(CASE WHEN status = 'Switched off' THEN 1 END) || ' switched off, ' || COUNT(CASE WHEN status = 'Planned' THEN 1 END) || ' planned' AS note
  FROM reporting.app_agents
UNION ALL
SELECT 2, 'Strategies', TO_CHAR(COUNT(*)), COUNT(change_note) || ' with a change coming' FROM reporting.app_strategies
UNION ALL
SELECT 3, 'Real money', 'None yet', 'Practice account: ' || clean_days || ' of 7 clean days' FROM reporting.app_clean_days
UNION ALL
SELECT 4, 'Strategy tests', CASE WHEN questions > 0 THEN answered || ' of ' || questions ELSE 'Not started' END, CASE WHEN questions > 0 THEN 'questions answered, ' || TO_CHAR(variants_tried, 'FM999G999G990') || ' variations tried' END
  FROM (SELECT COUNT(*) AS questions, COUNT(CASE WHEN status = 'answered' THEN 1 END) AS answered, NVL(MAX(variants_tried), 0) AS variants_tried
          FROM reporting.facts_sweeps)
UNION ALL
SELECT 5, 'Changes', TO_CHAR(COUNT(*)), 'in the last 7 days' FROM reporting.app_changes WHERE day > TRUNC(SYSDATE) - 7
UNION ALL
SELECT 6, 'Mac CPU', NVL(MAX(ROUND(average)) KEEP (DENSE_RANK LAST ORDER BY day) || '%', 'No data'), 'average over the last full day, target 50 to 60%'
  FROM reporting.app_utilisation WHERE host = 'Mac' AND what = 'CPU'
UNION ALL
SELECT 7, 'Database CPU', NVL(MAX(ROUND(average)) KEEP (DENSE_RANK LAST ORDER BY day) || '%', 'No data'), 'average over the last full day, target 80% or more'
  FROM reporting.app_utilisation WHERE host = 'Database' AND what = 'CPU'
UNION ALL
SELECT 8, 'Claude spend', NVL('$' || TO_CHAR(MAX(peak) KEEP (DENSE_RANK LAST ORDER BY day), 'FM990D00'), 'No data'), 'over 30 days, of a $5 limit'
  FROM reporting.app_utilisation WHERE host = 'Claude';

BEGIN
  FOR v IN (SELECT view_name FROM dba_views WHERE owner = 'REPORTING' AND view_name LIKE 'APP\_%' ESCAPE '\') LOOP
    EXECUTE IMMEDIATE 'GRANT READ ON reporting.' || v.view_name || ' TO reporting_app';
  END LOOP;
END;
/

SELECT 'ready' AS status, COUNT(*) AS views FROM dba_tab_privs WHERE grantee = 'REPORTING_APP' AND privilege = 'READ';
