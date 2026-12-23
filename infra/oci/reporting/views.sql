-- Everything the read-only login may see (decisions B144 and B145). scripts/reporting-db.sh
-- views runs this as ADMIN. Safe to run again. Anything new is added here as a view of its own.

-- Whether the newest copy arrived whole, and when.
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

-- How hard the database is working. CPU seconds only ever go up, until a restart, so
-- Prometheus can work out the average over any period.
GRANT READ ON sys.v_$con_sys_time_model TO reporting WITH GRANT OPTION;
GRANT READ ON sys.v_$parameter TO reporting WITH GRANT OPTION;
GRANT READ ON sys.dba_data_files TO reporting WITH GRANT OPTION;
CREATE OR REPLACE VIEW reporting.database_use AS
SELECT (SELECT ROUND(SUM(value) / 1e6, 2) FROM sys.v_$con_sys_time_model
         WHERE stat_name IN ('DB CPU', 'background cpu time')) AS cpu_seconds,
       (SELECT TO_NUMBER(value) FROM sys.v_$parameter WHERE name = 'cpu_count') AS cpus,
       -- Not Oracle's own sample data, which is about 200 GB and isn't ours.
       (SELECT SUM(bytes) FROM sys.dba_data_files WHERE tablespace_name != 'SAMPLESCHEMA') AS storage_bytes
  FROM dual;

GRANT READ ON reporting.load_status TO reporting_reader;
GRANT READ ON reporting.database_use TO reporting_reader;

SELECT CASE WHEN COUNT(*) = 2 THEN 'ready' ELSE 'not ready' END AS status,
       MAX(SYS_CONTEXT('USERENV', 'CLIENT_INFO')) AS sql_firewall
  FROM all_objects
 WHERE owner = 'REPORTING' AND object_name IN ('LOAD_STATUS', 'DATABASE_USE') AND status = 'VALID';
