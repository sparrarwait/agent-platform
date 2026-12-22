-- The login that answers questions about the reporting copy without ADMIN (decision B144).
-- scripts/reporting-db.sh reader makes a new password, fills in __READER_PASSWORD__ and runs
-- this as ADMIN. Safe to run again: it only changes the password.

-- What the reader may see. Anything new it needs is added here as a view, never a table.
CREATE OR REPLACE VIEW reporting.load_status AS
SELECT CASE WHEN f.loads > 0 AND f.rows_held = e.events THEN 'ready' ELSE 'not ready' END AS status,
       f.newest_file, f.rows_held, e.events, e.last_seq,
       ROUND((CAST(SYS_EXTRACT_UTC(f.loaded_at) AS DATE) - DATE '1970-01-01') * 86400) AS loaded_at_epoch
  FROM (SELECT COUNT(*) AS loads,
               MAX(object_name) KEEP (DENSE_RANK LAST ORDER BY loaded_at) AS newest_file,
               MAX(rows_held) KEEP (DENSE_RANK LAST ORDER BY loaded_at) AS rows_held,
               MAX(loaded_at) AS loaded_at
          FROM reporting.feed_loads) f
 CROSS JOIN (SELECT COUNT(*) AS events, NVL(MAX(seq), 0) AS last_seq FROM reporting.journal_events) e;

-- A runaway query stops after 30 seconds of CPU. The password doesn't expire by itself,
-- because nobody is there to change it: running the script again replaces it.
BEGIN
  EXECUTE IMMEDIATE 'CREATE PROFILE reporting_reader_limits LIMIT CPU_PER_CALL 3000 PASSWORD_LIFE_TIME UNLIMITED';
EXCEPTION
  WHEN OTHERS THEN
    IF SQLCODE != -2379 THEN RAISE; END IF; -- it already exists
END;
/

CREATE USER IF NOT EXISTS reporting_reader NO AUTHENTICATION;
ALTER USER reporting_reader IDENTIFIED BY "__READER_PASSWORD__" PROFILE reporting_reader_limits;
-- Even a permission granted by mistake can't let this login change anything.
ALTER USER reporting_reader READ ONLY;
GRANT CREATE SESSION TO reporting_reader;
GRANT READ ON reporting.load_status TO reporting_reader;

-- Lets it sign in over HTTPS, the only way in through the watchman's proxy (B38).
BEGIN
  ORDS_ADMIN.ENABLE_SCHEMA(
    p_enabled             => TRUE,
    p_schema              => 'REPORTING_READER',
    p_url_mapping_type    => 'BASE_PATH',
    p_url_mapping_pattern => 'reader',
    p_auto_rest_auth      => TRUE);
  COMMIT;
END;
/

-- Start SQL Firewall learning which statements this login runs. It blocks nothing yet. Oracle
-- doesn't say whether the free tier has it, so its answer is reported and never fails the run.
BEGIN
  EXECUTE IMMEDIATE q'[BEGIN
    DECLARE l_on NUMBER; l_known NUMBER;
    BEGIN
      SELECT COUNT(*) INTO l_on FROM dba_sql_firewall_status WHERE status = 'ENABLED';
      IF l_on = 0 THEN DBMS_SQL_FIREWALL.ENABLE; END IF;
      SELECT COUNT(*) INTO l_known FROM dba_sql_firewall_captures WHERE username = 'REPORTING_READER';
      IF l_known = 0 THEN
        DBMS_SQL_FIREWALL.CREATE_CAPTURE(username => 'REPORTING_READER', top_level_only => TRUE, start_capture => TRUE);
      END IF;
    END;
  END;]';
  DBMS_APPLICATION_INFO.SET_CLIENT_INFO('learning');
EXCEPTION
  WHEN OTHERS THEN DBMS_APPLICATION_INFO.SET_CLIENT_INFO(SUBSTR('not available: ' || SQLERRM, 1, 64));
END;
/

SELECT CASE WHEN
    (SELECT COUNT(*) FROM all_objects WHERE owner = 'REPORTING' AND object_name = 'LOAD_STATUS' AND status = 'VALID') = 1
    AND (SELECT COUNT(*) FROM all_users WHERE username = 'REPORTING_READER') = 1
  THEN 'ready' ELSE 'not ready' END AS status,
  SYS_CONTEXT('USERENV', 'CLIENT_INFO') AS sql_firewall FROM dual;
