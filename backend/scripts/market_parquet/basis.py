"""Offline maintenance only. Preview the exact revision list, compare, then approve."""

import argparse
import csv
import time
from pathlib import Path

import psycopg

CANDIDATES = """
CREATE TEMP TABLE labels ON COMMIT DROP AS
SELECT b.id,b.instrument_id,b.ts,b.revision_id,i.ticker,b.adjustment_type,
f.sha256,x.previous,x.sha256 AS backup_hash,
(d.session_date IS NOT NULL AND greatest(abs(d.open_adjusted-b.open),
abs(d.high_adjusted-b.high),abs(d.low_adjusted-b.low),abs(d.close_adjusted-b.close))<=0.001) ok,
(d.close_raw<>d.close_adjusted) distinguishes
FROM price_bars b JOIN instruments i ON b.instrument_id=i.id
JOIN market_data_revisions r ON r.id=b.revision_id
JOIN snapshot_market_revisions s ON s.revision_id=b.revision_id
LEFT JOIN market_ssi.basis_backup x ON x.revision_id=b.revision_id
 AND x.instrument_id=b.instrument_id AND x.ts=b.ts
LEFT JOIN (SELECT DISTINCT ON(ticker) ticker,sha256 FROM market_ssi.ssi_files
 ORDER BY ticker,loaded_at DESC,sha256) f ON f.ticker=i.ticker
LEFT JOIN market_ssi.ssi_daily d ON d.sha256=f.sha256
 AND d.session_date=(b.ts AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
WHERE r.provider='ssi-fcdata-v3' AND r.channel='historical' AND r.status='published'
 AND b.timeframe='1D' AND s.snapshot_id=%s
"""
FIELDS = ["snapshot", "revision", "ticker", "sha256", "rows", "eligible", "prior"]


def change(c, snapshot, cache, approval=None, rollback=False):
    if not c.info.dbname.endswith(("_qa", "_dev")):
        raise ValueError("offline DB required")
    with c.transaction():
        c.execute(
            "SET LOCAL lock_timeout='5s'; "
            "LOCK TABLE price_bars, market_query_scopes, market_ssi.ssi_files "
            "IN SHARE ROW EXCLUSIVE MODE"
        )
        if (
            c.execute(
                "SELECT FROM market_full_snapshots WHERE snapshot_id=%s", (snapshot,)
            ).fetchone()
            is None
        ):
            raise ValueError("unknown snapshot")
        c.execute(CANDIDATES, (snapshot,))
        rows = c.execute(
            """
          SELECT revision_id,ticker,coalesce(backup_hash,sha256),count(*),
          CASE WHEN %s THEN bool_and(previous IS NOT NULL AND adjustment_type='adjusted')
          ELSE bool_and(ok AND adjustment_type='unadjusted' AND previous IS NULL)
          AND bool_or(distinguishes) END eligible, min(adjustment_type)
          FROM labels GROUP BY revision_id,ticker,coalesce(backup_hash,sha256) ORDER BY 1,2""",
            (rollback,),
        ).fetchall()
        records = [
            [snapshot, r, t, h or "", str(n), str(bool(ok)), old] for r, t, h, n, ok, old in rows
        ]
        path = cache / f"basis-{time.time_ns()}.csv"
        with path.open("x", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(FIELDS)
            writer.writerows(records)
        if not approval:
            return path
        with open(approval, encoding="utf-8-sig") as f:
            it = csv.reader(f)
            if next(it) != FIELDS:
                raise ValueError("header")
            wanted = list(it)
        ids = {row[1] for row in wanted}
        if (
            not wanted
            or wanted != [row for row in records if row[1] in ids]
            or any(row[5] != "True" for row in wanted)
        ):
            raise ValueError("incomplete or stale approval")
        if (
            c.execute(
                """SELECT FROM market_query_scopes p JOIN labels l
           ON strpos(p.manifest::text,l.revision_id)>0 WHERE l.revision_id=ANY(%s) LIMIT 1""",
                (list(ids),),
            ).fetchone()
            is not None
        ):
            raise ValueError("revision pinned by SQL replay")
        # Never relabel a revision shared by a second immutable snapshot.
        if (
            c.execute(
                """SELECT FROM snapshot_market_revisions
               WHERE revision_id=ANY(%s) AND snapshot_id<>%s LIMIT 1""",
                (list(ids), snapshot),
            ).fetchone()
            is not None
        ):
            raise ValueError("revision shared by snapshots")
        count = sum(int(row[4]) for row in wanted)
        if not rollback:
            c.execute(
                """INSERT INTO market_ssi.basis_backup
                SELECT revision_id,instrument_id,ts,sha256,adjustment_type
                FROM labels WHERE revision_id=ANY(%s)""",
                (list(ids),),
            )
        changed = c.execute(
            """UPDATE price_bars b SET adjustment_type=
            CASE WHEN %s THEN l.previous ELSE 'adjusted' END
            FROM labels l WHERE b.id=l.id AND l.revision_id=ANY(%s)""",
            (rollback, list(ids)),
        ).rowcount
        if changed != count:
            raise ValueError("unexpected count")
        if rollback:
            c.execute("DELETE FROM market_ssi.basis_backup WHERE revision_id=ANY(%s)", (list(ids),))
        return path


if __name__ == "__main__":
    from dotenv import dotenv_values

    parser = argparse.ArgumentParser()
    parser.add_argument("config")
    parser.add_argument("--apply", metavar="APPROVAL_CSV")
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    env = dotenv_values(args.config, interpolate=False)
    with psycopg.connect(env["SSI_PARQUET_DSN"], autocommit=True) as c:
        if c.info.dbname != env["SSI_PARQUET_DB"] or not env["SSI_PARQUET_DB"].endswith(
            ("_qa", "_dev")
        ):
            raise SystemExit("offline DB required")
        print(
            change(
                c,
                env["SSI_PARQUET_SNAPSHOT"],
                Path(env["SSI_PARQUET_CACHE"]),
                args.apply,
                args.rollback,
            )
        )
