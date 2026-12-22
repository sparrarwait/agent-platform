-- Daily US share prices for the strategy sweeps (decision B146). scripts/reporting-db.sh prices
-- fills in __PRICES_URI__ and runs this as ADMIN after setup. Safe to run again.

CREATE TABLE IF NOT EXISTS reporting.prices (
  ticker       VARCHAR2(16)  NOT NULL,
  day          DATE          NOT NULL,
  open         BINARY_DOUBLE NOT NULL,
  high         BINARY_DOUBLE NOT NULL,
  low          BINARY_DOUBLE NOT NULL,
  close        BINARY_DOUBLE NOT NULL,
  volume       BINARY_DOUBLE NOT NULL,
  div_cash     BINARY_DOUBLE NOT NULL,
  split_factor BINARY_DOUBLE NOT NULL,
  adj_close    BINARY_DOUBLE NOT NULL,
  PRIMARY KEY (ticker, day)
);

CREATE TABLE IF NOT EXISTS reporting.prices_stage (
  ticker VARCHAR2(16), day DATE, open BINARY_DOUBLE, high BINARY_DOUBLE, low BINARY_DOUBLE,
  close BINARY_DOUBLE, volume BINARY_DOUBLE, div_cash BINARY_DOUBLE, split_factor BINARY_DOUBLE,
  adj_close BINARY_DOUBLE
);

CREATE TABLE IF NOT EXISTS reporting.price_loads (
  object_name VARCHAR2(200) PRIMARY KEY,
  loaded_at   TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
  rows_held   NUMBER NOT NULL
);

-- Each file is the whole history, so a load replaces everything in one step: a sweep sees the
-- old prices or the new ones, never a mixture. A file that is short changes nothing.
CREATE OR REPLACE PROCEDURE reporting.load_prices AUTHID DEFINER AS
  c_uri   CONSTANT VARCHAR2(500) := '__PRICES_URI__';
  l_name  VARCHAR2(200);
  l_count NUMBER;
BEGIN
  SELECT MAX(REGEXP_SUBSTR(object_name, '\d{8}T\d{6}Z-rows\d+\.parquet$'))
    INTO l_name
    FROM TABLE(DBMS_CLOUD.LIST_OBJECTS('OCI$RESOURCE_PRINCIPAL', c_uri));
  IF l_name IS NULL THEN
    RETURN;
  END IF;
  SELECT COUNT(*) INTO l_count FROM reporting.price_loads WHERE object_name = l_name;
  IF l_count > 0 THEN
    RETURN;
  END IF;

  EXECUTE IMMEDIATE 'TRUNCATE TABLE reporting.prices_stage';
  DBMS_CLOUD.COPY_DATA(
    table_name      => 'PRICES_STAGE',
    credential_name => 'OCI$RESOURCE_PRINCIPAL',
    file_uri_list   => c_uri || l_name,
    format          => '{"type":"parquet","schema":"first"}');
  SELECT COUNT(*) INTO l_count FROM reporting.prices_stage;
  IF l_count = 0 OR l_count != TO_NUMBER(REGEXP_SUBSTR(l_name, '-rows(\d+)\.', 1, 1, NULL, 1)) THEN
    RAISE_APPLICATION_ERROR(-20003, l_name || ' loaded ' || l_count || ' rows');
  END IF;

  DELETE FROM reporting.prices;
  INSERT INTO reporting.prices (ticker, day, open, high, low, close, volume, div_cash, split_factor, adj_close)
    SELECT ticker, day, open, high, low, close, volume, div_cash, split_factor, adj_close
      FROM reporting.prices_stage;
  INSERT INTO reporting.price_loads (object_name, rows_held) VALUES (l_name, l_count);
  COMMIT;
  EXECUTE IMMEDIATE 'TRUNCATE TABLE reporting.prices_stage';
END;
/

BEGIN
  DBMS_SCHEDULER.DROP_JOB('REPORTING.LOAD_PRICES_HOURLY');
EXCEPTION
  WHEN OTHERS THEN
    IF SQLCODE != -27475 THEN RAISE; END IF; -- there was no job to replace
END;
/
BEGIN
  DBMS_SCHEDULER.CREATE_JOB(
    job_name        => 'REPORTING.LOAD_PRICES_HOURLY',
    job_type        => 'STORED_PROCEDURE',
    job_action      => 'REPORTING.LOAD_PRICES',
    repeat_interval => 'FREQ=HOURLY;BYMINUTE=50',
    job_class       => 'LOW',
    enabled         => TRUE);
END;
/
