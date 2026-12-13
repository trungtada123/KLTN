"""PostgreSQL transaction tests. Always isolated, including simulated deltas."""

import os
from datetime import date, timedelta

import psycopg
import pytest
from scripts.market_parquet.pipeline import publish


@pytest.fixture
def db():
    dsn = os.getenv("SSI_PARQUET_TEST_DSN")
    if not dsn:
        pytest.skip("Needs disposable migrated PostgreSQL")
    with psycopg.connect(dsn, autocommit=True) as c, c.transaction(force_rollback=True):
        if not c.info.dbname.endswith(("_qa", "_test")):
            pytest.fail("isolated QA DB only")
        yield c


def batch(h, n=3, changed=None):
    rows = []
    for day in range(n):
        prices = ["5.0000"] * 8
        if day == 0 and changed is not None:
            prices[changed] = "6.0000"
        rows.append(
            "\t".join(["QATEST", (date(2000, 1, 1) + timedelta(days=day)).isoformat(), *prices])
        )
    return [("QATEST", h * 64, rows)]


def test_resync(db):
    publish(db, batch("a"), True)
    publish(db, batch("a"), True)
    assert db.execute(
        "SELECT count(*) FROM market_ssi.ssi_checks WHERE ticker='QATEST'"
    ).fetchone() == (1,)
    publish(db, batch("b", 4, 5), True)
    publish(db, batch("c", 4, 1), True)
    assert db.execute(
        "SELECT new_sessions,adjusted_changes,raw_changes FROM market_ssi.ssi_checks "
        "WHERE ticker='QATEST' ORDER BY checked_at"
    ).fetchall() == [(3, 0, 0), (1, 1, 0), (0, 1, 1)]
    with pytest.raises(psycopg.errors.RaiseException):
        publish(db, batch("b", 4, 5), True)
    assert db.execute(
        "SELECT DISTINCT sha256 FROM market_ssi.ssi_daily_latest WHERE ticker='QATEST'"
    ).fetchall() == [("c" * 64,)]


@pytest.mark.parametrize("missing", [0, 1, 2])
def test_missing_session(db, missing):
    publish(db, batch("d"), True)
    items = batch("e")
    items[0][2].pop(missing)
    with pytest.raises(psycopg.errors.RaiseException):
        publish(db, items, True)
    assert db.execute(
        "SELECT count(*) FROM market_ssi.ssi_daily_latest WHERE ticker='QATEST'"
    ).fetchone() == (3,)


def test_external_daily_lookup_reads_separate_database(db):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.contexts.query.infrastructure.ssi_daily_quote import read_external_quote
    from pydantic import SecretStr

    record = db.execute(
        "SELECT ticker,session_date,close_raw,close_adjusted,sha256 "
        "FROM market_ssi.ssi_daily_latest ORDER BY ticker,session_date LIMIT 1"
    ).fetchone()
    if not record:
        pytest.skip("Needs published daily prices")
    ticker, day, raw, adjusted, sha = record
    task = SimpleNamespace(
        entities=[SimpleNamespace(ticker=ticker)],
        time_scope=SimpleNamespace(date=day),
        task_id="ssi_daily_both",
        metrics=["price_bars.close"],
    )
    url = SecretStr(os.environ["SSI_PARQUET_TEST_DSN"])
    now = datetime.now(UTC)
    result = read_external_quote(url, task, now, str)
    assert result["dataset_snapshot_id"] == "ssi-parquet-" + sha
    assert [c["value"] for c in result["claims"]] == [str(raw), str(adjusted)]
    task.time_scope.date = now.date() + timedelta(days=10)
    missing = read_external_quote(url, task, now, str)
    assert missing["source_status"] == "insufficient"
    assert "claims" not in missing
