-- The reporting database's copy of the journal (decisions B35, B111 and B112).
-- scripts/reporting-db.sh fills in __FEED_URI__ and runs this as ADMIN. Safe to run again.

-- Owns the copy and the loader. Nobody can sign in as it.
CREATE USER IF NOT EXISTS reporting NO AUTHENTICATION DEFAULT TABLESPACE data QUOTA 10G ON data;
GRANT CREATE TABLE TO reporting;
GRANT EXECUTE ON dbms_cloud TO reporting;
GRANT READ, WRITE ON DIRECTORY data_pump_dir TO reporting;

BEGIN
  DBMS_CLOUD_ADMIN.ENABLE_RESOURCE_PRINCIPAL();
  DBMS_CLOUD_ADMIN.ENABLE_RESOURCE_PRINCIPAL(username => 'REPORTING');
END;
/

CREATE TABLE IF NOT EXISTS reporting.journal_events (
  seq       NUMBER          PRIMARY KEY,
  event_at  VARCHAR2(64)    NOT NULL,
  actor     VARCHAR2(128)   NOT NULL,
  kind      VARCHAR2(256)   NOT NULL,
  payload   VARCHAR2(32767) NOT NULL,
  prev_hash VARCHAR2(64)    NOT NULL,
  hash      VARCHAR2(64)    NOT NULL
);

CREATE TABLE IF NOT EXISTS reporting.journal_stage (
  seq       NUMBER,
  event_at  VARCHAR2(64),
  actor     VARCHAR2(128),
  kind      VARCHAR2(256),
  payload   VARCHAR2(32767),
  prev_hash VARCHAR2(64),
  hash      VARCHAR2(64)
);

CREATE TABLE IF NOT EXISTS reporting.feed_loads (
  object_name VARCHAR2(200) PRIMARY KEY,
  loaded_at   TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
  rows_held   NUMBER NOT NULL,
  rows_added  NUMBER NOT NULL
);

-- Loads the newest file it hasn't loaded yet. All or nothing: a file that is short, or that
-- comes from a journal other than the one already held, changes nothing and fails the job.
CREATE OR REPLACE PROCEDURE reporting.load_journal AUTHID DEFINER AS
  c_uri   CONSTANT VARCHAR2(500) := '__FEED_URI__';
  l_name  VARCHAR2(200);
  l_count NUMBER;
  l_last  NUMBER;
  l_held  NUMBER;
  l_match NUMBER;
  l_added NUMBER;
BEGIN
  SELECT MAX(REGEXP_SUBSTR(object_name, '\d{8}T\d{6}Z-rows\d+-seq\d+\.parquet$'))
    INTO l_name
    FROM TABLE(DBMS_CLOUD.LIST_OBJECTS('OCI$RESOURCE_PRINCIPAL', c_uri));
  IF l_name IS NULL THEN
    RETURN;
  END IF;
  SELECT COUNT(*) INTO l_count FROM reporting.feed_loads WHERE object_name = l_name;
  IF l_count > 0 THEN
    RETURN;
  END IF;

  EXECUTE IMMEDIATE 'TRUNCATE TABLE reporting.journal_stage';
  DBMS_CLOUD.COPY_DATA(
    table_name      => 'JOURNAL_STAGE',
    credential_name => 'OCI$RESOURCE_PRINCIPAL',
    file_uri_list   => c_uri || l_name,
    format          => '{"type":"parquet","schema":"first"}');

  SELECT COUNT(*), NVL(MAX(seq), 0) INTO l_count, l_last FROM reporting.journal_stage;
  IF l_count != TO_NUMBER(REGEXP_SUBSTR(l_name, '-rows(\d+)-', 1, 1, NULL, 1))
     OR l_last != TO_NUMBER(REGEXP_SUBSTR(l_name, '-seq(\d+)\.', 1, 1, NULL, 1)) THEN
    RAISE_APPLICATION_ERROR(-20001, l_name || ' loaded ' || l_count || ' rows up to ' || l_last);
  END IF;

  SELECT NVL(MAX(seq), 0) INTO l_held FROM reporting.journal_events;
  IF l_held > 0 THEN
    SELECT COUNT(*) INTO l_match
      FROM reporting.journal_events e
      JOIN reporting.journal_stage s ON s.seq = e.seq AND s.hash = e.hash
     WHERE e.seq = l_held;
    IF l_match = 0 THEN
      RAISE_APPLICATION_ERROR(-20002, l_name || ' does not contain event ' || l_held || ' as already loaded');
    END IF;
  END IF;

  INSERT INTO reporting.journal_events (seq, event_at, actor, kind, payload, prev_hash, hash)
    SELECT seq, event_at, actor, kind, payload, prev_hash, hash
      FROM reporting.journal_stage WHERE seq > l_held;
  l_added := SQL%ROWCOUNT;
  INSERT INTO reporting.feed_loads (object_name, rows_held, rows_added) VALUES (l_name, l_count, l_added);
  COMMIT;
END;
/

BEGIN
  DBMS_SCHEDULER.DROP_JOB('REPORTING.LOAD_JOURNAL_HOURLY');
EXCEPTION
  WHEN OTHERS THEN
    IF SQLCODE != -27475 THEN RAISE; END IF; -- there was no job to replace
END;
/

-- Hourly, so a late copy still arrives. It does nothing when there is no new file.
BEGIN
  DBMS_SCHEDULER.CREATE_JOB(
    job_name        => 'REPORTING.LOAD_JOURNAL_HOURLY',
    job_type        => 'STORED_PROCEDURE',
    job_action      => 'REPORTING.LOAD_JOURNAL',
    repeat_interval => 'FREQ=HOURLY;BYMINUTE=40',
    job_class       => 'TP',
    enabled         => TRUE);
END;
/

SELECT CASE WHEN
    (SELECT COUNT(*) FROM all_objects WHERE owner = 'REPORTING' AND object_name = 'LOAD_JOURNAL' AND status = 'VALID') = 1
    AND (SELECT COUNT(*) FROM all_scheduler_jobs WHERE owner = 'REPORTING' AND enabled = 'TRUE') = 1
  THEN 'ready' ELSE 'not ready' END AS status FROM dual;
