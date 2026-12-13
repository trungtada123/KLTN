"""One queue, one writer per role. All data paths are external to the repo."""

import argparse
import asyncio
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import httpx
import psycopg
from app.contexts.market.infrastructure.ssi_client import (
    SsiApiCredentialMapping,
    SsiCredentials,
    SsiEndpointMap,
    extract_token_response,
)

from .ingest import HERE, docker
from .limits import BASE, MAX_BYTES, VN, Gate, Pause, download, log, next_due, reset_delay

UNIVERSE = """
WITH stocks AS (
 SELECT DISTINCT i.ticker,s.status,i.exchange FROM public.market_symbol_sync s
 JOIN public.instruments i ON i.id=s.instrument_id
 JOIN public.market_full_snapshots m ON m.snapshot_id=%s
 CROSS JOIN LATERAL (SELECT m.manifest::jsonb->'symbols' AS symbols OFFSET 0) j
 WHERE i.active AND i.ticker ~ '^[A-Z][A-Z0-9]{2,9}$'
 AND j.symbols->i.ticker->>'asset_type'='Stock'
), latest AS (
 SELECT DISTINCT ON(ticker) ticker,sha256 FROM market_ssi.ssi_files
 ORDER BY ticker,loaded_at DESC,sha256
)
SELECT ticker,status,exchange,sha256 FROM stocks LEFT JOIN latest USING(ticker)
ORDER BY status='no_data',ticker
"""


def digest(buf):
    return hashlib.sha256(buf).hexdigest()


def lock(path):
    f = path.open("a+b")
    f.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise
    return f


def mark(db, t, state, due, sha=None):
    db.execute("INSERT OR REPLACE INTO queue VALUES(?,?,?,?,?)", (t, state, time.time(), due, sha))
    db.commit()


async def auth(client, gate):
    env = os.environ
    cred = SsiCredentials(
        consumer_id="",
        consumer_secret="",
        public_key=env.get("SSI_FCDATA_PUBLIC_KEY", ""),
        private_key=env["SSI_FCDATA_PRIVATE_KEY"],
        api_key=env["SSI_FCDATA_API_KEY"],
        api_secret=env["SSI_FCDATA_API_SECRET"],
    )
    await gate.wait()
    response = await client.post(
        BASE + SsiEndpointMap(api_base_url=BASE).auth_token_path,
        json=SsiApiCredentialMapping.documented_contract().token_payload(cred),
        headers={"Accept-Language": "vi"},
        follow_redirects=False,
    )
    if not response.is_success:
        gate.pause(
            max(
                900 if response.status_code in (401, 403) else 300,
                reset_delay(response.headers, time.time()) + 5,
            )
        )
        response.raise_for_status()
    gate.observe(response.headers)
    return extract_token_response(response.json())[0]


async def fetch(cache, db, stocks, limit):
    jobs = {t: (s, d, h) for t, s, d, h in db.execute("SELECT ticker,state,due,sha FROM queue")}
    todo = [
        row
        for row in stocks
        if jobs.get(row[0], ("", 0, None))[1] <= time.time()
        and jobs.get(row[0], ("",))[0] != "pending"
    ]
    todo.sort(key=lambda row: (row[1] == "no_data", jobs.get(row[0], ("", 0))[1], row[0]))
    log("universe", len(stocks), "due", len(todo))
    if not todo:
        return
    key = digest(os.environ["SSI_FCDATA_API_KEY"].encode())
    gate_dir = Path.home() / ".astrofi-ssi-guards"
    gate_dir.mkdir(exist_ok=True)
    with lock(gate_dir / (key + ".lock")), sqlite3.connect(gate_dir / (key + ".db")) as quota:
        quota.executescript(
            "CREATE TABLE IF NOT EXISTS guard(until REAL); "
            "INSERT INTO guard SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM guard);"
        )
        gate = Gate(quota)
        used = sum(p.stat().st_size for p in cache.rglob("*") if p.is_file())
        quota.execute("CREATE TABLE IF NOT EXISTS streak(n INTEGER)")
        quota.execute("INSERT INTO streak SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM streak)")
        quota.commit()
        failures = quota.execute("SELECT n FROM streak").fetchone()[0]
        async with httpx.AsyncClient(timeout=35, trust_env=False, follow_redirects=False) as client:
            for t, status, _, latest in todo[:limit]:
                if (
                    db.execute("SELECT count(*) FROM queue WHERE state='pending'").fetchone()[0]
                    >= 100
                    or shutil.disk_usage(cache).free < 2 * MAX_BYTES
                    or used + MAX_BYTES > int(os.getenv("SSI_PARQUET_MAX_BYTES", str(4 * 1024**3)))
                ):
                    log("capacity reached")
                    break
                if "authorization" not in client.headers:
                    client.headers["Authorization"] = "Bearer " + await auth(client, gate)
                try:
                    buf = await download(client, gate, t)
                except Pause:
                    raise
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                    code = (
                        exc.response.status_code
                        if isinstance(exc, httpx.HTTPStatusError)
                        else type(exc).__name__
                    )
                    log(t, "error", code)
                    mark(db, t, str(code), time.time() + (259200 if code == 404 else 1800))
                    if code != 404 or status != "no_data":
                        failures += 1
                        quota.execute("UPDATE streak SET n=?", (failures % 3,))
                        gate.pause(2**failures)
                        if failures >= 3:
                            gate.pause(300)
                            raise Pause from None
                    continue
                if failures:
                    quota.execute("UPDATE streak SET n=0")
                    quota.commit()
                failures = 0
                if buf is None:
                    mark(db, t, "no_daily_file", time.time() + 259200)
                    log(t, "no_daily_file")
                    continue
                h = digest(buf)
                if h == latest:
                    mark(db, t, "ready", next_due(datetime.now(VN)), h)
                elif (cache / f"{t}-{h}.review").exists():
                    mark(db, t, "review", time.time() + 86400, h)
                else:
                    path = cache / f"{t}-{h}.parquet"
                    if not path.exists() or digest(path.read_bytes()) != h:
                        tmp = path.with_suffix(".part")
                        tmp.write_bytes(buf)
                        tmp.replace(path)
                        used += len(buf)
                    mark(db, t, "pending", 0, h)
                log(t, len(buf), "bytes", gate.count, "requests")


def decode_file(path, t, h):
    if not re.fullmatch("[A-Z][A-Z0-9]{2,9}", t) or not re.fullmatch("[0-9a-f]{64}", h):
        raise ValueError("identifier")
    if path.stat().st_size > MAX_BYTES:
        return {"error": "oversize"}
    buf = path.read_bytes()
    if digest(buf) != h or len(buf) > MAX_BYTES:
        return {"error": "hash"}
    result = json.loads(
        docker(
            "run",
            "--rm",
            "-i",
            "--network=none",
            "--read-only",
            "--memory=768m",
            "--cpus=1",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            os.environ["SSI_PARQUET_IMAGE"],
            t,
            data=buf,
        )
    )
    if result.get("error"):
        return result
    if not result["rows"]:
        result["error"] = "no_rows"
    elif result["excluded"]:
        last_good = max(line.split("\t")[1] for line in result["rows"])
        if any(not day or day > last_good for day, _ in result["excluded"]):
            result["error"] = "unverified_last_session"
    return result


def verify(c, snapshot, t, rows):
    from decimal import Decimal

    reference = c.execute((HERE / "verify.sql").read_text("utf8"), (snapshot, [t])).fetchall()
    current = {r[1]: list(map(Decimal, r[6:])) for r in (line.split("\t") for line in rows)}
    if not current:
        return 0, 0, "empty"
    if max(current) > datetime.now(VN).date().isoformat():
        return 0, 0, "future"
    days = {r[2].isoformat() for r in reference}
    pairs = [(current[r[2].isoformat()], r[3:7]) for r in reference if r[2].isoformat() in current]
    diff = sum(
        any(abs(x - y) > Decimal("0.001") for x, y in zip(a, b, strict=True)) for a, b in pairs
    )
    problem = ""
    if days and (
        max(days) > max(current)
        or not pairs
        or any(day >= min(current) and day not in current for day in days)
    ):
        problem = "incomplete"
    elif diff:
        # A validated historical revision can legitimately change. Require
        # an explicit audit before overriding an older reference snapshot.
        problem = "revision_difference"
    return len(pairs), diff, problem


def publish(c, items, apply):
    with c.transaction(force_rollback=not apply):
        c.execute(
            "SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='60s'; "
            "SELECT pg_advisory_xact_lock(hashtext('market_ssi_v3'))"
        )
        c.execute(
            "CREATE TEMP TABLE incoming (LIKE market_ssi.ssi_daily, "
            "PRIMARY KEY(ticker,session_date)) ON COMMIT DROP"
        )
        with c.cursor().copy("COPY incoming FROM STDIN") as copy:
            for t, h, lines in items:
                for line in lines:
                    values = line.split("\t")
                    if len(values) != 10 or values[0] != t:
                        raise ValueError("decoder")
                    copy.write_row([h, *values])
        c.execute((HERE / "store.sql").read_text("utf8"))


def retire(cache, db, t, h, reason):
    receipt = cache / f"{t}-{h}.review"
    if not receipt.exists():
        receipt.write_text(reason, encoding="utf8")
    mark(db, t, "review", time.time() + 86400, h)
    log(t, "review", reason)


def save(c, cache, db, items, apply):
    if not items:
        return
    try:
        publish(c, items, apply)
    except (psycopg.errors.RaiseException, psycopg.IntegrityError, psycopg.DataError) as exc:
        if not apply:
            raise
        if len(items) > 1:
            i = len(items) // 2
            save(c, cache, db, items[:i], apply)
            save(c, cache, db, items[i:], apply)
        else:
            retire(cache, db, *items[0][:2], type(exc).__name__)
        return
    for t, h, lines in items:
        log(t, len(lines), "committed" if apply else "rolled back")
        if apply:
            mark(db, t, "ready", next_due(datetime.now(VN)), h)


def consume(c, cache, db, snapshot, stocks, mode, args):
    allowed = {r[0] for r in stocks}
    audit = mode in ("audit", "recover")
    jobs = [
        (t, h)
        for t, h in db.execute(
            "SELECT ticker,sha FROM queue WHERE state=? ORDER BY ticker",
            ("review" if audit else "pending",),
        )
        if t in allowed
    ]
    if mode == "recover":
        with open(args.approval, encoding="utf-8-sig") as f:
            approved = {
                (r["ticker"], r["sha256"]): (
                    int(r["valid"]),
                    int(r["excluded"]),
                    int(r["pairs"]),
                    int(r["differences"]),
                    r["reason"],
                )
                for r in csv.DictReader(f)
            }
        if not approved or not approved.keys() <= set(jobs):
            raise ValueError("approval")
        jobs = list(approved)
    log(mode, len(jobs), "files")
    with (cache / f"{mode}-{time.time_ns()}.csv").open("x", encoding="utf8", newline="") as out:
        report = csv.writer(out)
        report.writerow(["ticker", "sha256", "valid", "excluded", "pairs", "differences", "reason"])
        batch = []
        for t, h in jobs:
            path = cache / f"{t}-{h}.parquet"
            result = decode_file(path, t, h)
            lines = result.get("rows", [])
            excluded = result.get("excluded", [])
            pairs, diff, problem = verify(c, snapshot, t, lines)
            reason = result.get("error") or problem or ("excluded" if excluded else "")
            report.writerow([t, h, len(lines), len(excluded), pairs, diff, reason])
            if excluded:
                with (cache / f"{t}-{h}-{time.time_ns()}.excluded.csv").open("x", newline="") as f:
                    csv.writer(f).writerows(excluded)
            if mode == "audit":
                continue
            if mode == "recover":
                if approved[t, h] != (
                    len(lines),
                    len(excluded),
                    pairs,
                    diff,
                    reason,
                ) or reason not in ("excluded", "revision_difference"):
                    raise ValueError("recovery blocked")
                reason = ""
            if reason:
                if mode == "pilot":
                    raise ValueError("invalid pilot")
                retire(cache, db, t, h, reason)
                continue
            batch.append((t, h, lines))
            if len(batch) == 20:
                save(c, cache, db, batch, args.apply)
                batch = []
        save(c, cache, db, batch, args.apply)


def coverage(c, cache, db, snapshot, stocks):
    states = dict(db.execute("SELECT ticker,state FROM queue"))
    with (cache / f"coverage-{time.time_ns()}.csv").open("x", newline="") as f:
        report = csv.writer(f)
        report.writerow(
            [
                "ticker",
                "exchange",
                "snapshot",
                "sync",
                "queue",
                "sha256",
                "valid",
                "start",
                "end",
                "paired",
                "differences",
                "status",
            ]
        )
        for t, status, exchange, h in stocks:
            rows = (
                c.execute(
                    "SELECT * FROM market_ssi.ssi_daily WHERE sha256=%s ORDER BY session_date", (h,)
                ).fetchall()
                if h
                else []
            )
            report.writerow(
                [
                    t,
                    exchange,
                    snapshot,
                    status,
                    states.get(t),
                    h,
                    len(rows),
                    rows[0][2] if rows else "",
                    rows[-1][2] if rows else "",
                    *verify(c, snapshot, t, ["\t".join(map(str, r[1:])) for r in rows]),
                ]
            )


def execute(mode, argv):
    parser = argparse.ArgumentParser()
    if mode == "recover":
        parser.add_argument("--approval", required=True)
    if mode == "pilot":
        parser.add_argument("--symbols", nargs="+", required=True)
    if mode in ("pilot", "recover"):
        parser.add_argument("--apply", action="store_true")
    else:
        parser.set_defaults(apply=mode == "import")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    cache = Path(os.environ["SSI_PARQUET_CACHE"])
    if args.limit <= 0:
        raise ValueError("limit")
    if mode == "pilot" and not args.apply:
        # A preview must never leave a file for the background importer.
        cache = cache / "preview"
        cache.mkdir(exist_ok=True)
    snapshot = os.environ["SSI_PARQUET_SNAPSHOT"]
    if not os.environ["SSI_PARQUET_DB"].endswith(("_qa", "_dev")):
        raise ValueError("offline DB required")
    if not snapshot or os.getenv("SSI_PARQUET_ENABLED", "").lower() != "true":
        raise ValueError("disabled")
    with (
        lock(cache / ("worker.lock" if mode in ("download", "pilot") else "import.lock")),
        psycopg.connect(os.environ["SSI_PARQUET_DSN"], autocommit=True, connect_timeout=8) as c,
        sqlite3.connect(cache / "queue.db", timeout=15) as db,
    ):
        if c.execute("SELECT current_database()").fetchone()[0] != os.environ["SSI_PARQUET_DB"]:
            raise ValueError("wrong db")
        stocks = c.execute(UNIVERSE, (snapshot,)).fetchall()
        if not stocks or len(stocks) != len({s[0] for s in stocks}):
            raise ValueError("universe")
        db.executescript(
            "CREATE TABLE IF NOT EXISTS queue(ticker TEXT PRIMARY KEY,"
            "state TEXT,at REAL,due REAL,sha TEXT);"
            "CREATE TABLE IF NOT EXISTS identity(target TEXT);"
        )
        identity = json.dumps([os.environ["SSI_PARQUET_DB"], c.info.host, c.info.port])
        db.execute(
            "INSERT INTO identity SELECT ? WHERE NOT EXISTS (SELECT 1 FROM identity)", (identity,)
        )
        db.commit()
        if db.execute("SELECT target FROM identity").fetchone()[0] != identity:
            raise ValueError("foreign queue")
        if mode == "coverage":
            return coverage(c, cache, db, snapshot, stocks)
        if (
            mode == "download"
            and not os.getenv("SSI_PARQUET_SYMBOLS")
            and os.getenv("SSI_PARQUET_FULL_SYNC", "").lower() != "true"
        ):
            raise ValueError("choose pilot tickers or explicitly enable full sync")
        if mode in {"import", "download"} and os.getenv("SSI_PARQUET_SYMBOLS"):
            subset = set(os.environ["SSI_PARQUET_SYMBOLS"].split(","))
            stocks = [r for r in stocks if r[0] in subset]
            if not stocks or len(stocks) != len(subset):
                raise ValueError("symbols")
        if mode == "pilot":
            stocks = [s for s in stocks if s[0] in args.symbols]
            if not 0 < len(stocks) == len(args.symbols) <= min(args.limit, 20):
                raise ValueError("pilot")
        if mode in ("download", "pilot"):
            try:
                asyncio.run(fetch(cache, db, stocks, args.limit))
            except Pause:
                log("cooldown")
                if mode == "pilot":
                    raise
                return
            if mode == "download":
                return
            for ticker, _, _, latest in stocks:
                job = db.execute("SELECT state FROM queue WHERE ticker=?", (ticker,)).fetchone()
                if not job or (job[0] != "pending" and not (job[0] == "ready" and latest)):
                    raise ValueError("pilot incomplete")
            with lock(cache / "import.lock"):
                consume(c, cache, db, snapshot, stocks, mode, args)
        else:
            consume(c, cache, db, snapshot, stocks, mode, args)
