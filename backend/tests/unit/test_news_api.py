"""API, canonical evidence and snapshot regressions on an isolated test-only corpus."""

from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import news_query, query
from app.api.v1.credentials import request_vault
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.core.config import Settings
from app.db.models import Base
from app.db.session import get_db
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

AS_OF = datetime(2026, 10, 2, 12, tzinfo=UTC)


@pytest.fixture
def news_client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    settings = Settings(
        news_mode="snapshot", news_retrieval="bm25", llm_enabled=False, ssi_live_enabled=False
    )
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    monkeypatch.setattr(query.service, "_traces", {})

    def sessions():
        with Session(engine, expire_on_commit=False) as db:
            yield db

    original = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = sessions
    app.dependency_overrides[request_vault] = lambda: object()
    with Session(engine) as db:
        doc = NewsDocument(
            id="news_test_one",
            source_id="cafef",
            source_name="CafeF",
            source_type="media",
            origin_group="test-press-release",
            canonical_url="https://cafef.vn/test-news.html",
            title="FPT công bố kết quả",
            text=(
                "FPT công bố doanh thu 100 tỷ đồng trong báo cáo đã đăng. "
                "Đây là dữ liệu chỉ dùng trong kiểm thử."
            ),
            published_at=AS_OF - timedelta(hours=2),
            first_seen_at=AS_OF - timedelta(hours=1),
            ingested_at=AS_OF - timedelta(hours=1),
            available_at=AS_OF - timedelta(hours=1),
            tickers=["FPT"],
            retention="excerpt",
        )
        repo = SqlAlchemyNewsRepository(db)
        repo.save_documents([doc])
        snapshot = repo.freeze_snapshot(AS_OF)
        db.commit()
    yield TestClient(app, base_url="http://127.0.0.1"), snapshot, engine
    app.dependency_overrides.clear()
    app.dependency_overrides.update(original)
    engine.dispose()


def test_news_api_snapshot_uses_its_boundary_and_persists_exact_evidence(news_client):
    client, snapshot, engine = news_client
    response = client.post(
        "/api/v1/query", json={"question": "Tin tức FPT hôm nay", "dataset_snapshot_id": snapshot}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success", data
    assert data["claims"][0]["support_status"] == "reported"
    evidence = data["claims"][0]["evidence"][0]
    assert evidence["quote"] == "FPT công bố doanh thu 100 tỷ đồng trong báo cáo đã đăng."
    assert evidence["source_url"] == "https://cafef.vn/test-news.html"
    query.service._traces.clear()
    trace = client.get(f"/api/v1/traces/{data['trace_id']}").json()
    assert trace == data
    assert trace["claims"][0]["evidence_ids"][0].startswith("evo_")
    assert "news_final_synthesis_rules" in data["warnings"]
    assert "Đánh giá bằng chứng" in data["answer"]


def test_news_library_exposes_metadata_and_versions_without_publisher_full_text(news_client):
    client, _, _ = news_client
    response = client.get("/api/v1/query/news/library?limit=1")
    assert response.status_code == 200
    data = response.json()
    assert data["total_articles"] == data["total_versions"] == 1
    assert data["latest_published_at"] == data["items"][0]["published_at"]
    assert "available_tickers" not in data
    coverage = client.get("/api/v1/query/news/library?include_tickers=true&limit=1").json()
    assert coverage["available_tickers"] == ["FPT"]
    assert data["items"][0]["source"] == "CafeF"
    assert data["items"][0]["tickers"] == ["FPT"]
    assert data["items"][0]["version_count"] == 1
    assert "text" not in data["items"][0]
    assert data["content_policy"] == "excerpts_and_links"
    assert client.get("/api/v1/query/news/library?search=FPT").json()["filtered_articles"] == 1
    assert client.get("/api/v1/query/news/library?search=missing").json()["items"] == []


def test_exact_ticker_library_applies_issuer_relevance_before_limit(news_client):
    client, _, engine = news_client
    with Session(engine) as db:
        original = SqlAlchemyNewsRepository(db).load_documents()[0]
        other = NewsDocument.model_validate({**original.model_dump(), **{
            "id": "news_incidental", "title": "Hòa Phát công bố kết quả",
            "text": "Hòa Phát công bố kết quả. FPT chỉ được nhắc để so sánh.",
            "canonical_url": "https://cafef.vn/hpg-incidental.html", "content_hash": "",
            "source_content_hash": "", "tickers": ["FPT", "HPG"],
            "published_at": AS_OF,
            "available_at": AS_OF,
        }})
        SqlAlchemyNewsRepository(db).save_documents([other])
        db.commit()
    data = client.get("/api/v1/query/news/library?ticker=fpt&limit=1").json()
    assert data["filtered_articles"] == 1
    assert [row["title"] for row in data["items"]] == ["FPT công bố kết quả"]
    coverage = client.get("/api/v1/query/news/library?include_tickers=true&limit=1").json()
    assert coverage["available_tickers"] == ["FPT", "HPG"]
    assert data["latest_published_at"] == data["items"][0]["published_at"]
    assert data["latest_published_at"] < coverage["latest_published_at"]
    assert client.get("/api/v1/query/news/library?ticker=VCB").json()["items"] == []
    assert client.get("/api/v1/query/news/library?ticker=FPT&search=missing").json()["items"] == []


def test_exact_ticker_library_excludes_school_tournament(news_client):
    client, _, engine = news_client
    with Session(engine) as db:
        repo = SqlAlchemyNewsRepository(db)
        original = repo.load_documents()[0]
        school = NewsDocument.model_validate({**original.model_dump(), **{
            "id": "news_school_tournament", "title": "Tứ kết nam: FPT Tây Hà Nội",
            "text": "Trường THPT FPT Tây Hà Nội thi đấu vòng tứ kết bóng rổ học sinh.",
            "canonical_url": "https://cafef.vn/test-school-tournament.html",
            "content_hash": "", "source_content_hash": "",
            "published_at": AS_OF, "available_at": AS_OF,
        }})
        repo.save_documents([school])
        db.commit()
    data = client.get("/api/v1/query/news/library?ticker=FPT&limit=1").json()
    assert data["filtered_articles"] == 1
    assert [row["title"] for row in data["items"]] == ["FPT công bố kết quả"]


def test_news_catalog_keeps_symbols_outside_the_market_fixture_universe(news_client):
    client, _, engine = news_client
    with Session(engine) as db:
        repo = SqlAlchemyNewsRepository(db)
        original = repo.load_documents()[0]
        doc = NewsDocument.model_validate({**original.model_dump(), **{
            "id": "news_ors_appointment", "title": "TPS bổ nhiệm Quyền Tổng Giám đốc",
            "text": "Chứng khoán Tiên Phong (TPS, mã chứng khoán: ORS) bổ nhiệm Quyền Tổng Giám đốc.",
            "canonical_url": "https://cafef.vn/test-ors-appointment.html",
            "content_hash": "", "source_content_hash": "", "tickers": ["ORS"],
        }})
        repo.save_documents([doc])
        db.commit()
    data = client.get("/api/v1/query/news/library?include_tickers=true&limit=1").json()
    assert data["available_tickers"] == ["FPT", "ORS"]
    ors = client.get("/api/v1/query/news/library?ticker=ORS").json()
    assert ors["filtered_articles"] == 1
    assert [item["title"] for item in ors["items"]] == [doc.title]


def test_status_repair_appends_current_annotation_without_rewriting_historical_snapshot(
    news_client,
):
    from scripts.repair_news_event_status import repair

    _, _, engine = news_client
    text = (
        "FPT thông báo phát hành cổ phiếu thưởng. "
        "Phần lẻ thập phân phát sinh (nếu có) sẽ bị hủy bỏ."
    )
    with Session(engine) as db:
        repo = SqlAlchemyNewsRepository(db)
        document = NewsDocument(
            id="test_false_rounding_cancellation",
            source_id="cafef",
            source_name="CafeF",
            source_type="media",
            canonical_url="https://cafef.vn/test-rounding.chn",
            title="FPT phát hành cổ phiếu thưởng",
            text=text,
            first_seen_at=AS_OF - timedelta(hours=1),
            ingested_at=AS_OF - timedelta(hours=1),
            available_at=AS_OF - timedelta(hours=1),
            published_at=AS_OF - timedelta(hours=2),
            annotation_known_at=AS_OF - timedelta(hours=1),
            event_id="test_event_rounding",
            event_status="cancelled",
            event_status_quote="Phần lẻ thập phân phát sinh (nếu có) sẽ bị hủy bỏ",
            retention="excerpt",
            tickers=["FPT"],
        )
        repo.save_documents([document])
        old_snapshot = repo.freeze_snapshot(AS_OF)
        db.commit()
        changes = repair(db, known_at=AS_OF + timedelta(hours=1))
        assert any(change["document_id"] == document.id for change in changes)
        db.commit()
        current = next(doc for doc in repo.load_documents() if doc.id == document.id)
        historical = next(doc for doc in repo.load_documents(old_snapshot) if doc.id == document.id)
        assert current.event_status != "cancelled"
        assert current.annotation_known_at == AS_OF + timedelta(hours=1)
        assert historical.event_status == "cancelled"
        assert current.content_hash == historical.content_hash == document.content_hash
        assert current.text == historical.text == text
        assert repair(db, known_at=AS_OF + timedelta(hours=2)) == []


def test_snapshot_and_historical_queries_never_call_discovery(news_client, monkeypatch):
    client, snapshot, engine = news_client

    def forbidden(*args):
        pytest.fail("historical/snapshot queries must not call live discovery")

    monkeypatch.setattr(news_query, "collector", forbidden)
    data = client.post(
        "/api/v1/query",
        json={
            "question": "Tin tức FPT",
            "options": {"news_mode": "live"},
            "context": {"as_of": (AS_OF - timedelta(days=180)).isoformat()},
        },
    ).json()
    assert data["status"] == "insufficient_evidence"
    assert not data["claims"]
    assert (
        client.post(
            "/api/v1/query", json={"question": "Tin tức FPT", "dataset_snapshot_id": snapshot}
        ).status_code
        == 200
    )


def test_unknown_news_snapshot_and_timezone_validation(news_client):
    client, _, _ = news_client
    data = client.post(
        "/api/v1/query", json={"question": "Tin tức FPT", "dataset_snapshot_id": "missing"}
    ).json()
    assert data["status"] == "insufficient_evidence"
    assert "news_snapshot_not_found" in data["warnings"]
    assert (
        client.post(
            "/api/v1/query",
            json={"question": "Tin tức FPT", "context": {"as_of": "2026-10-02T12:00:00"}},
        ).status_code
        == 422
    )


def test_historical_mixed_news_refuses_current_market_data(news_client, monkeypatch):
    client, snapshot, _ = news_client

    async def market(*args, **kwargs):
        return query.QueryResponse(
            trace_id="tr_test_market",
            status="success",
            answer="Dữ liệu thị trường kiểm thử.",
            claims=[
                {"ticker": "FPT", "metric": "latest_close", "value": 100, "source": "test-market"}
            ],
            warnings=[],
            dataset_snapshot_id="test-market-snapshot",
        )

    async def forbidden(*args, **kwargs):
        pytest.fail("historical mixed query must not read current market data")

    monkeypatch.setattr(query, "_query_market", forbidden)
    data = client.post(
        "/api/v1/query",
        json={
            "question": "Giá cổ phiếu FPT và tin tức FPT hôm nay",
            "dataset_snapshot_id": snapshot,
        },
    ).json()
    kinds = {claim["claim_type"] for claim in data["claims"]}
    assert kinds == {"fact"}
    assert data["status"] == "partial"
    assert "market_snapshot_not_in_news_manifest" in data["warnings"]
    assert "market_and_news_have_separate_provenance" in data["warnings"]


def test_explicit_news_mode_routes_terse_topic_without_discovery(news_client, monkeypatch):
    client, snapshot, _ = news_client

    async def forbidden(*args, **kwargs):
        pytest.fail("explicit snapshot news must not dispatch to market")

    monkeypatch.setattr(query, "_query_market", forbidden)
    data = client.post(
        "/api/v1/query",
        json={
            "question": "FPT",
            "dataset_snapshot_id": snapshot,
            "options": {"news_mode": "snapshot"},
        },
    ).json()
    assert data["status"] == "success"
    assert data["claims"][0]["claim_type"] == "fact"


def test_live_mixed_query_keeps_each_agent_provenance(news_client, monkeypatch):
    client, snapshot, _ = news_client
    settings = Settings(
        news_mode="live", news_retrieval="bm25", llm_enabled=False, ssi_live_enabled=False
    )
    monkeypatch.setattr(query, "get_settings", lambda: settings)

    async def news(*args, **kwargs):
        return {
            "trace_id": "tr_test_live_mixed",
            "status": "success",
            "answer": "News test",
            "claims": [],
            "warnings": [],
            "dataset_snapshot_id": snapshot,
        }

    async def market(*args, **kwargs):
        return query.QueryResponse(
            trace_id="tr_test_market",
            status="success",
            answer="Market test",
            claims=[
                {"ticker": "FPT", "metric": "latest_close", "value": 100, "source": "test-market"}
            ],
            warnings=[],
            dataset_snapshot_id="test-market-snapshot",
        )

    monkeypatch.setattr(query, "answer_news_request", news)
    monkeypatch.setattr(query, "_query_market", market)
    data = client.post(
        "/api/v1/query", json={"question": "Giá cổ phiếu FPT và tin tức hôm nay"}
    ).json()
    assert data["claims"][0]["claim_type"] == "market_metric"
    assert data["claims"][0]["source"] == "test-market"
    assert data["claims"][0]["dataset_snapshot_id"] == "test-market-snapshot"
    assert "market_and_news_have_separate_provenance" in data["warnings"]


def test_mixed_query_stores_one_final_trace_without_reusing_intermediate_claim_ids(
    news_client, monkeypatch
):
    from app.db.models import QueryTraceRecord
    from sqlalchemy import func, select

    client, _, engine = news_client
    settings = Settings(
        news_mode="live", news_retrieval="bm25", llm_enabled=False, ssi_live_enabled=False
    )
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    monkeypatch.setenv("MARKET_DATA_MODE", "fixture")
    monkeypatch.setenv("QUERY_TRACE_MODE", "database")
    monkeypatch.setattr(
        query.service,
        "answer",
        lambda request: {
            "trace_id": "tr_intermediate_market",
            "status": "success",
            "answer": "FPT: 100 VND.",
            "claims": [
                {
                    "id": "cl_intermediate_market",
                    "ticker": "FPT",
                    "metric": "close",
                    "value": 100,
                    "source": "test-only-market",
                }
            ],
            "warnings": [],
            "dataset_snapshot_id": "test-market-label",
        },
    )
    data = client.post("/api/v1/query", json={"question": "Giá FPT và tin tức gần đây"}).json()
    assert "trace_persistence_unavailable" not in data["warnings"]
    market_claim = next(claim for claim in data["claims"] if claim["claim_type"] == "market_metric")
    assert market_claim["id"].startswith(f"cl_{data['trace_id']}_market_")
    assert market_claim["agent_claim_id"] == "cl_intermediate_market"
    assert market_claim["agent_trace_id"] == "tr_intermediate_market"
    query.service._traces.clear()
    assert client.get(f"/api/v1/traces/{data['trace_id']}").json() == data
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(QueryTraceRecord)) == 1


def test_reused_span_preserves_verification_metadata_per_trace(news_client):
    from copy import deepcopy

    from app.contexts.query.infrastructure.trace_repository import load_result, persist_result

    client, snapshot, engine = news_client
    first = client.post(
        "/api/v1/query", json={"question": "Tin tức FPT hôm nay", "dataset_snapshot_id": snapshot}
    ).json()
    second = deepcopy(first)
    second["trace_id"] = "tr_second_verification_context"
    for ordinal, claim in enumerate(second["claims"]):
        claim["id"] = f"cl_second_verification_context_{ordinal}"
    second["claims"][0]["support_status"] = "disputed"
    second["claims"][0]["status"] = "disputed"
    second["claims"][0]["evidence"][0]["status"] = "disputed"
    with Session(engine) as db:
        persist_result(
            db, result=second, question="Storage regression only", user_id=None, as_of=AS_OF
        )
        assert (
            load_result(db, first["trace_id"])["claims"][0]["evidence"][0]["status"] == "reported"
        )
        assert (
            load_result(db, second["trace_id"])["claims"][0]["evidence"][0]["status"] == "disputed"
        )
