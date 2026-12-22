-- Load the newest file now, then say what the database holds (scripts/reporting-db.sh load).
BEGIN
  reporting.load_journal;
END;
/
SELECT CASE WHEN loads > 0 THEN 'ready' ELSE 'nothing loaded yet' END AS status,
       newest_file, rows_held, events
  FROM (SELECT COUNT(*) AS loads,
               MAX(object_name) KEEP (DENSE_RANK LAST ORDER BY loaded_at) AS newest_file,
               MAX(rows_held) KEEP (DENSE_RANK LAST ORDER BY loaded_at) AS rows_held
          FROM reporting.feed_loads)
 CROSS JOIN (SELECT COUNT(*) AS events FROM reporting.journal_events);
