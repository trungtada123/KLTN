CREATE TEMP TABLE prior ON COMMIT DROP AS
SELECT d.* FROM (SELECT DISTINCT ticker FROM incoming) names
CROSS JOIN LATERAL (SELECT sha256 FROM market_ssi.ssi_files WHERE ticker=names.ticker
                    ORDER BY loaded_at DESC,sha256 LIMIT 1) f
JOIN market_ssi.ssi_daily d ON d.sha256=f.sha256;
ANALYZE prior;
ANALYZE incoming;
-- Require all previously accepted sessions, including the leading edge.
DO $$
BEGIN
    IF EXISTS (
        WITH bounds AS (
            SELECT ticker,min(session_date) lo,max(session_date) hi,count(*) n
            FROM incoming GROUP BY ticker
        ), previous AS (
            SELECT ticker,max(session_date) last_day,count(*) total
            FROM prior GROUP BY ticker
        )
        SELECT FROM bounds b JOIN previous p USING(ticker)
        JOIN prior d USING(ticker)
        LEFT JOIN incoming i USING(ticker,session_date)
        WHERE b.hi<p.last_day OR i.ticker IS NULL
           OR b.n < 0.99*p.total OR b.lo>p.last_day
           OR (b.lo>d.session_date AND b.hi<=p.last_day)
    ) THEN RAISE EXCEPTION 'Incomplete or stale SSI history'; END IF;
    IF EXISTS (
        SELECT FROM incoming i JOIN market_ssi.ssi_files f USING(sha256,ticker)
        JOIN prior d USING(ticker,session_date)
        WHERE d.sha256<>i.sha256
    ) THEN RAISE EXCEPTION 'Previously superseded SSI file'; END IF;
END $$;
-- Replaying a file after a process failure must not add another audit event.
WITH delta AS (
    SELECT i.ticker,i.sha256,i.session_date,d.sha256 prior_sha,
      d.sha256 IS NOT NULL AND
      (i.open_adjusted,i.high_adjusted,i.low_adjusted,i.close_adjusted) <>
      (d.open_adjusted,d.high_adjusted,d.low_adjusted,d.close_adjusted) adj,
      d.sha256 IS NOT NULL AND
      (i.open_raw,i.high_raw,i.low_raw,i.close_raw) <>
      (d.open_raw,d.high_raw,d.low_raw,d.close_raw) raw
    FROM incoming i LEFT JOIN prior d USING(ticker,session_date)
    WHERE NOT EXISTS (SELECT FROM market_ssi.ssi_files f WHERE f.sha256=i.sha256)
)
INSERT INTO market_ssi.ssi_checks
(ticker,prior_sha,incoming_sha,latest_session,new_sessions,adjusted_changes,raw_changes,first_changed,last_changed)
SELECT ticker,max(prior_sha),sha256,max(session_date),count(*) FILTER(WHERE prior_sha IS NULL),
       count(*) FILTER(WHERE adj),count(*) FILTER(WHERE raw),
       min(session_date) FILTER(WHERE adj OR raw),max(session_date) FILTER(WHERE adj OR raw)
FROM delta GROUP BY ticker,sha256
RETURNING ticker,latest_session,new_sessions,adjusted_changes,raw_changes,first_changed,last_changed;
INSERT INTO market_ssi.ssi_files(sha256,ticker)
SELECT DISTINCT sha256,ticker FROM incoming ON CONFLICT DO NOTHING;
INSERT INTO market_ssi.ssi_daily SELECT * FROM incoming ON CONFLICT DO NOTHING;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM incoming)
       OR EXISTS (SELECT * FROM incoming EXCEPT SELECT * FROM market_ssi.ssi_daily WHERE sha256 IN (SELECT sha256 FROM incoming))
       OR EXISTS (SELECT * FROM market_ssi.ssi_daily WHERE sha256 IN (SELECT sha256 FROM incoming)
                  EXCEPT SELECT * FROM incoming)
    THEN RAISE EXCEPTION 'SSI file verification failed'; END IF;
END $$;
SELECT ticker,count(*),min(session_date),max(session_date) FROM incoming GROUP BY ticker ORDER BY ticker;
DROP TABLE pg_temp.prior, pg_temp.incoming;
