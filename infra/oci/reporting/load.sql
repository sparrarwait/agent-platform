-- Load the newest file now, then say what the database holds (scripts/reporting-db.sh load).
BEGIN
  reporting.load_journal;
END;
/
SELECT CASE WHEN COUNT(*) > 0 THEN 'ready' ELSE 'nothing loaded yet' END AS status,
       MAX(object_name) KEEP (DENSE_RANK LAST ORDER BY loaded_at) AS newest_file,
       MAX(rows_held) KEEP (DENSE_RANK LAST ORDER BY loaded_at) AS rows_held,
       (SELECT COUNT(*) FROM reporting.journal_events) AS events
  FROM reporting.feed_loads;
