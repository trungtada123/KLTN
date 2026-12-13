"""Boundaries for daily prices. No external requests."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from app.api.v1.query import QueryRequest
from app.contexts.query.infrastructure.market_query_execution import _label_daily_close
from app.contexts.query.infrastructure.ssi_daily_quote import price_plan
from app.workers import full_market as fm
from scripts.market_parquet.limits import Gate, Pause, download
from scripts.market_parquet.pipeline import lock

CONTEXT = {
    "entities": [
        {"ticker": t, "id": t, "services": ["market"]} for t in ["AAA", "BBB", "VND", "A32"]
    ]
}


def plan(q, **kwargs):
    return price_plan(QueryRequest(question=q, **kwargs), CONTEXT, None)


@pytest.mark.parametrize(
    ("question", "basis"),
    [
        ("Giá gốc AAA", "unadjusted"),
        ("Giá chưa điều chỉnh AAA", "unadjusted"),
        ("Gia khong dieu chinh VND", "unadjusted"),
        ("Gia da dieu chinh A32", "adjusted"),
        ("Giá AAA trước và sau điều chỉnh", "both"),
        ("Cả hai loại giá AAA", "both"),
        ("Giá điều chỉnh và giá gốc AAA", "both"),
    ],
)
def test_explicit(question, basis):
    task = plan(question).tasks[0]
    assert task.task_id == "ssi_daily_" + basis
    assert task.metrics == ["price_bars.close"]


@pytest.mark.parametrize(
    "text",
    [
        "Giá AAA",
        "Giá gốc AAA và BBB",
        "Giá gốc AAA ngày 31/2/2025",
        "Giá gốc AAA và tin tức",
        "Giá gốc AAA trong phiên",
        "Giá gốc AAA ngày 1/1/2025 và 2/1/2025",
        "Giá gốc AAA cao nhất và thấp nhất",
        "Giá gốc CCC",
        "Giá gốc AAA tháng trước",
    ],
)
def test_preserve_other_queries(text):
    assert plan(text) is None


@pytest.mark.parametrize(
    "scope",
    [
        {"context": {"period": "2026"}},
        {"context": {"ticker": "BBB"}},
        {"context": {"portfolio_id": "a"}},
        {"context": {"document_id": "b"}},
        {"context": {"as_of": datetime.now(UTC)}},
        {"dataset_snapshot_id": "old"},
        {"options": {"force_refresh": True}},
    ],
)
def test_no_scope_escape(scope):
    assert plan("Giá gốc AAA", **scope) is None


def test_no_label_for_derived_metric():
    data = {"columns": [{"name": "r"}], "rows": [{"r": "1"}]}
    _label_daily_close(data, {"metric": "r", "measure": "return"}, "adjusted")
    assert data["columns"] == [{"name": "r"}]


def test_exclusive_lock(tmp_path):
    with lock(tmp_path / "test.lock"), pytest.raises(OSError):
        lock(tmp_path / "test.lock")


@pytest.mark.parametrize("status", [401, 403, 429, 302])
async def test_pause_or_no_redirect(status):
    import sqlite3
    import time

    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE guard(until REAL); INSERT INTO guard VALUES(0)")
    gate = Gate(db)

    def respond(request):
        return httpx.Response(status, headers={"location": "https://example.org"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as client:
        with pytest.raises(Pause if status != 302 else httpx.HTTPStatusError):
            await download(client, gate, "AAA")
    assert gate.count == 1
    if status != 302:
        assert db.execute("SELECT until FROM guard").fetchone()[0] > time.time() + (
            299 if status == 429 else 899
        )


async def test_reject_partial_repricing(monkeypatch):
    def point(i):
        return SimpleNamespace(timestamp=i, open=i, high=i, low=i, close=i)

    fetch = AsyncMock(return_value=([point(1), point(2)], {"rejected_count": 1}))
    monkeypatch.setattr(fm, "fetch_history", fetch)
    with pytest.raises(fm.FullMarketSourceError, match="incomplete_repricing"):
        await fm.reconcile_history(None, "AAA", [point(1)], [point(2)], {}, 1, 2, False)
    fetch.assert_awaited_once()


@pytest.mark.parametrize("url", ["sqlite:///other", "bad-url", "postgresql://"])
def test_invalid_external_database_is_not_used(url):
    from app.contexts.query.infrastructure.ssi_daily_quote import read_external_quote
    from pydantic import SecretStr

    reply = read_external_quote(SecretStr(url), None, None, None)
    assert reply["reason"] == "ssi_parquet_unavailable"
    assert url not in str(reply)


def test_empty_read_dsn_keeps_legacy_database():
    from app.core.config import Settings

    assert not Settings(ssi_parquet_read_dsn="").ssi_parquet_read_dsn
