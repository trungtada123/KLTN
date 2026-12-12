"""Live News routing with real evidence, repository and snapshots, offline I/O doubles."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from unittest.mock import AsyncMock

import pytest
from app.api.v1 import news_query
from app.api.v1.query import QueryRequest
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.providers import CollectionResult
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID
from app.contexts.query.application.query_plan import QueryPlan
from app.contexts.query.infrastructure import ai_query_runtime as runtime
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable
from app.core.config import Settings
from app.core.gemini_pool_budget import _deadline
from app.db.models import Base
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_ai_query_runtime import ask, new_conversation, plan
from test_ai_query_runtime import client as client

QUESTION = (
    "Theo VnExpress trong 7 ngày qua, nhân sự số FPT giúp tập đoàn Nhật giảm "
    "bao nhiêu phần trăm sai sót? Dẫn link bài gốc."
)
EXCERPT = "Nhân sự số FPT giúp tập đoàn Nhật giảm 80% sai sót khi xử lý đơn hàng."


def article(key="target", ticker="FPT", text=EXCERPT, *, age=2, source="vnexpress"):
    publisher = SOURCE_BY_ID[source]
    stamp = datetime.now(UTC) - timedelta(minutes=age)
    return NewsDocument(
        id=key,
        title=text,
        text=text,
        source_id=publisher.id,
        source_type=publisher.source_type,
        source_name=publisher.name,
        origin_group=publisher.origin_group,
        canonical_url=f"https://{publisher.domains[0]}/test-{key}.html",
        tickers=[ticker],
        retention="excerpt",
        published_at=stamp,
        first_seen_at=stamp,
        available_at=stamp,
        ingested_at=stamp,
    )


class Harness:
    """Only simulated boundaries are collector and Gemini. Keep one isolated DB per test."""

    def __init__(self, db, settings):
        self.db = db
        self.settings = settings
        self.repo = SqlAlchemyNewsRepository(db, artifact_root=Path(settings.news_artifact_dir))
        self.collect = AsyncMock(return_value=CollectionResult([], [], {}))
        self.rankings = []
        self.rejected = set()

    def enabled(self):
        return True

    async def rank_news(self, question, candidates, **kwargs):
        self.rankings.append(candidates)
        return [item["id"] for item in candidates if item["title"] not in self.rejected]

    def save(self, *documents):
        self.repo.save_documents(documents)
        self.db.commit()

    async def run(self, question=QUESTION, *, planned=None, **request_kwargs):
        return await news_query.answer_news_request(
            QueryRequest(question=question, **request_kwargs),
            self.db,
            planned_query=planned,
        )


@pytest.fixture
def news(monkeypatch, tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    settings = Settings(
        news_mode="live",
        news_enabled=True,
        news_retrieval="semantic",
        news_artifact_dir=str(tmp_path),
        news_worker_state_dir=tmp_path / "worker",
        operations_status_dir=None,
        _env_file=None,
    )
    with Session(engine, expire_on_commit=False) as db:
        harness = Harness(db, settings)
        monkeypatch.setattr(news_query, "get_settings", lambda: settings)
        monkeypatch.setattr(news_query, "collector", lambda *args, **kwargs: harness)
        monkeypatch.setattr(news_query, "gemini_text_to_sql", harness)
        yield harness
    engine.dispose()


def citations(result):
    return [item for claim in result["claims"] for item in claim["evidence"]]


@pytest.mark.asyncio
async def test_empty_archive_collect_once_then_reuse_and_rephrase(news):
    target = article()
    news.collect.return_value = CollectionResult([target], [], {"article_text_verified": 1})
    for index, question in enumerate(
        (
            QUESTION,
            QUESTION,
            "Theo VnExpress, nhân sự số FPT giúp doanh nghiệp Nhật giảm sai sót bao nhiêu %?",
        )
    ):
        result = await news.run(question)
        assert result["status"] == "success"
        discovery = result["_news_discovery"]
        assert discovery["attempted"] is (index == 0)
        assert discovery["cited_versions"]["collected_this_turn"] == int(index == 0)
        assert discovery["cited_versions"]["previously_saved"] == int(index != 0)
        (evidence,) = citations(result)
        assert evidence["source_url"] == target.canonical_url
        assert evidence["quote"] == EXCERPT
        assert evidence["source_hash"] == target.content_hash
        (stored,) = news.repo.load_documents(result["dataset_snapshot_id"])
        assert stored.text[evidence["char_start"] : evidence["char_end"]] == evidence["quote"]
    news.collect.assert_awaited_once()
    assert len(news.repo.load_documents()) == 1
    assert len(news.rankings) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "issue",
    [
        "wrong_event",
        "wrong_publisher",
        "stale",
        "missing_percentage",
        "unrelated_percentage",
    ],
)
async def test_a_matching_ticker_is_not_sufficient(news, issue):
    if issue == "wrong_event":
        old = article("other", text="FPT triển khai chương trình đào tạo kỹ sư tại Hà Nội.")
        news.rejected.add(old.title)
    elif issue == "unrelated_percentage":
        old = article(
            "other",
            text=(
                "Nhân sự số FPT giúp tập đoàn Nhật giảm sai sót khi xử lý đơn hàng. "
                "Đơn vị triển khai cho biết tốc độ xử lý được cải thiện. "
                "Trong mảng giáo dục, doanh thu tăng 5% so với năm trước."
            ),
        )
    elif issue == "wrong_publisher":
        old = article("other", source="cafef")
    elif issue == "stale":
        old = article("other", age=60 * 24 * 45)
    else:
        old = article("other", text="Nhân sự số FPT giúp tập đoàn Nhật giảm sai sót.")
    news.save(old)
    news.collect.return_value = CollectionResult([article()], [], {})
    result = await news.run()
    news.collect.assert_awaited_once()
    assert any(item["quote"] == EXCERPT for item in citations(result))


@pytest.mark.asyncio
async def test_old_ingestion_can_answer_fixed_event_but_latest_needs_refresh(news):
    news.save(article(age=60 * 24 * 2))
    fixed = await news.run()
    assert fixed["status"] == "success"
    news.collect.assert_not_awaited()
    await news.run("Tin tức FPT mới nhất là gì?")
    news.collect.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["Tin tức ACB", "Tin tức ACB về tăng trưởgn tín dụng?"])
async def test_broad_or_misspelt_topic_with_known_issuer_can_discover(news, question):
    doc = article("loan", "ACB", "ACB tăng trưởng tín dụng 12% trong năm.", source="vietstock")
    news.collect.return_value = CollectionResult([doc], [], {})
    result = await news.run(question)
    news.collect.assert_awaited_once()
    assert citations(result)[0]["source_document_id"] == doc.id


@pytest.mark.asyncio
async def test_partial_company_coverage_collects_missing_issuer_and_retains_both(news):
    news.save(article("existing", "FPT", "FPT công bố kết quả kinh doanh.", source="cafef"))
    incoming = article("new", "HPG", "HPG công bố kết quả kinh doanh.", source="vietstock")
    news.collect.return_value = CollectionResult([incoming], [], {})
    result = await news.run("Tin tức FPT và HPG")
    news.collect.assert_awaited_once()
    assert news.collect.await_args.args[0].tickers == ["HPG"]
    assert {item["source_document_id"] for item in citations(result)} == {"existing", "new"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "restriction",
    [
        "text",
        "selector",
        "config",
        "blocked",
        "as_of",
        "pinned",
        "ambiguous",
        "knowledge_day",
    ],
)
async def test_discovery_never_overrides_archive_boundaries(news, restriction):
    question = QUESTION
    request = {}
    planned = plan_news_query(question, mode="live")
    if restriction == "text":
        question += " Chỉ đọc kho tin đã lưu."
    elif restriction == "selector":
        request["options"] = {"news_mode": "snapshot"}
    elif restriction == "config":
        news.settings.news_mode = "snapshot"
    elif restriction == "blocked":
        news.settings.news_live_discovery_enabled = False
        request["options"] = {"news_mode": "live", "force_refresh": True}
    elif restriction == "as_of":
        request["context"] = {"as_of": datetime.now(UTC)}
    elif restriction == "pinned":
        request["dataset_snapshot_id"] = news.repo.freeze_snapshot(datetime.now(UTC))
        news.db.commit()
    elif restriction == "knowledge_day":
        question = "Tính đến ngày 10/12/2025, tin tức FPT có gì?"
    else:
        question, planned = "Hôm nay có gì?", None
    result = await news.run(question, planned=planned, **request)
    news.collect.assert_not_awaited()
    assert not result["claims"]


@pytest.mark.asyncio
async def test_old_publication_day_is_not_a_knowledge_boundary(news):
    day = (datetime.now(UTC) - timedelta(days=30)).strftime("%d/%m/%Y")
    await news.run(f"Tin tức HPG đăng ngày {day}")
    news.collect.assert_awaited_once()


@pytest.mark.asyncio
async def test_web_intent_does_not_skip_refresh_or_loop_on_failure(news):
    news.save(article())
    news.collect.side_effect = TimeoutError()
    result = await news.run("Tìm trên web. " + QUESTION)
    news.collect.assert_awaited_once()
    assert result["_news_discovery"]["status"] == "failed"
    assert citations(result)[0]["quote"] == EXCERPT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(),
        GeminiUnavailable("unavailable", status_code=503),
    ],
)
async def test_ranking_failure_does_not_prompt_unrelated_network_retries(news, error):
    news.save(article())
    news.rank_news = AsyncMock(side_effect=error)
    result = await news.run()
    news.collect.assert_not_awaited()
    assert any("semantic" in warning for warning in result["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["RSS provider failed", "SearXNG discovery failed"])
async def test_one_provider_failure_does_not_discard_fetched_evidence(news, failure):
    news.collect.return_value = CollectionResult(
        [article()],
        [failure],
        {
            "attempted_discovery_provider_count": 2,
            "successful_discovery_provider_count": 1,
            "discovery_failures": 1,
        },
    )
    result = await news.run()
    assert result["_news_discovery"]["status"] == "partial"
    assert failure in result["_news_discovery"]["warnings"]
    assert citations(result)[0]["quote"] == EXCERPT


@pytest.mark.asyncio
async def test_no_internet_and_no_verified_source_never_invents_evidence(news):
    news.collect.side_effect = OSError("network unavailable")
    result = await news.run()
    news.collect.assert_awaited_once()
    assert result["status"] == "insufficient_evidence"
    assert result["_news_discovery"]["status"] == "failed"
    assert not result["claims"]
    assert "80%" not in result["answer"]


@pytest.mark.asyncio
async def test_unregistered_publisher_cannot_be_cited_or_persisted(news):
    invalid = article().model_copy(update={"canonical_url": "https://invalid.example/news"})
    news.collect.return_value = CollectionResult([invalid], [], {})
    result = await news.run()
    news.collect.assert_awaited_once()
    assert not result["claims"] and not news.repo.load_documents()


def test_mixed_query_discovers_only_the_news_task(client, news, monkeypatch):
    browser, market, _ = client

    async def interpret(question, *args, **kwargs):
        data = plan(question).model_dump()
        data["tasks"].append(
            {
                "task_id": "event",
                "service": "news",
                "operation": "latest",
                "interpreted_question": "Tin tức FPT",
                "entities": [{"mention": "FPT", "ticker": "FPT", "entity_id": "FPT"}],
            }
        )
        return QueryPlan.model_validate(data)

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    response = ask(browser, new_conversation(browser), "Giá đóng cửa AAA và tin tức FPT")
    assert response.status_code == 200
    assert len(market.calls) == 1
    news.collect.assert_awaited_once()
    assert news.collect.await_args.args[0].tickers == ["FPT"]


@pytest.mark.asyncio
async def test_revision_preserves_earlier_snapshot_and_uses_new_text(news):
    old = article("original", text=EXCERPT.replace("80%", "65%"), age=60)
    news.save(old)
    snapshot = news.repo.freeze_snapshot(datetime.now(UTC) - timedelta(minutes=30))
    news.db.commit()
    revised = article("correction")
    revised = revised.model_copy(
        update={
            "canonical_url": old.canonical_url,
            "published_at": old.published_at,
            "updated_at": revised.ingested_at,
        }
    )
    news.collect.return_value = CollectionResult([revised], [], {})
    result = await news.run(options={"news_mode": "live"})
    assert result["_news_discovery"]["counts"]["new_versions"] == 1
    assert [item["source_document_id"] for item in citations(result)] == [revised.id]
    pinned = await news.run(dataset_snapshot_id=snapshot)
    assert [item["quote"] for item in citations(pinned)] == [old.text]
    news.collect.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "age", "discover"),
    [
        ("failed", 1, True),
        ("ok", 500, True),
        ("ok", 1, False),
    ],
)
async def test_latest_checks_worker_health_with_recent_evidence(news, status, age, discover):
    news.save(article())
    state = news.settings.news_worker_state_dir
    state.mkdir()
    stamp = datetime.now(UTC) - timedelta(minutes=age)
    (state / "latest.json").write_text(
        json.dumps(
            {
                "event": "cycle_completed",
                "status": status,
                "completed_at": stamp.isoformat(),
            }
        ),
        encoding="utf-8",
    )
    result = await news.run("Tin mới nhất của FPT")
    assert result["_news_discovery"]["attempted"] is discover
    assert news.collect.await_count == int(discover)


@pytest.mark.asyncio
async def test_database_error_does_not_trigger_discovery(news, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OperationalError(None, None, OSError("unavailable"))

    monkeypatch.setattr(SqlAlchemyNewsRepository, "load_documents", unavailable)
    result = await news.run()
    assert "news_storage_unavailable" in result["warnings"]
    news.collect.assert_not_awaited()
    assert not news.rankings


@pytest.mark.asyncio
async def test_parallel_questions_wait_for_persisted_evidence_instead_of_refetching(news):
    planned = plan_news_query(QUESTION, mode="live")
    entered, release = asyncio.Event(), asyncio.Event()

    async def collect(*args, **kwargs):
        entered.set()
        await release.wait()
        return CollectionResult([article()], [], {})

    news.collect.side_effect = collect
    async with asyncio.timeout(5):
        with Session(news.db.get_bind(), expire_on_commit=False) as second_db:
            owner = asyncio.create_task(news.run(planned=planned))
            await entered.wait()
            follower = asyncio.create_task(
                news_query.answer_news_request(
                    QueryRequest(question=QUESTION),
                    second_db,
                    planned_query=planned,
                )
            )
            await asyncio.sleep(0)
            release.set()
            first, second = await asyncio.gather(owner, follower)
    news.collect.assert_awaited_once()
    assert first["_news_discovery"]["counts"]["saved_versions"] == 1
    assert second["_news_discovery"]["cache_hit"]
    for result in (first, second):
        assert [item["quote"] for item in citations(result)] == [EXCERPT]
        assert len(news.repo.load_documents(result["dataset_snapshot_id"])) == 1


@pytest.mark.asyncio
async def test_discovery_honors_remaining_turn_budget_and_cancels_slow_collector(news):
    cancelled = asyncio.Event()

    async def no_response(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    news.collect.side_effect = no_response
    token = _deadline.set(monotonic() + 0.5)
    try:
        async with asyncio.timeout(3):
            result = await news.run()
    finally:
        _deadline.reset(token)
    news.collect.assert_awaited_once()
    assert cancelled.is_set()
    assert result["_news_discovery"]["status"] == "failed"
    assert not result["claims"]


@pytest.mark.parametrize(
    ("question", "status"),
    [
        (QUESTION, "complete"),
        ("Tổng hợp các tin tức FPT mới nhất trong 7 ngày qua", "partial"),
    ],
)
def test_http_provider_health_is_distinct_from_answer_coverage(
    client,
    news,
    monkeypatch,
    question,
    status,
):
    browser, _, _ = client
    browser.app.state.ai_calendar_clock = lambda: datetime.now(UTC)
    news.collect.return_value = CollectionResult(
        [article()],
        ["RSS discovery failed."],
        {
            "attempted_discovery_provider_count": 2,
            "successful_discovery_provider_count": 1,
            "discovery_failures": 1,
        },
    )

    async def interpret(question, *args, **kwargs):
        return QueryPlan.model_validate(
            {
                "original_question": question,
                "action": "execute",
                "tasks": [
                    {
                        "task_id": "news1",
                        "service": "news",
                        "operation": "latest",
                        "interpreted_question": question,
                        "time_scope": {"kind": "rolling", "unit": "calendar_days", "count": 7},
                        "entities": [{"mention": "FPT", "ticker": "FPT", "entity_id": "FPT"}],
                    }
                ],
            }
        )

    synthesize = runtime.synthesize_news_result

    async def local_synthesis(*args, **kwargs):
        return await synthesize(*args, **{**kwargs, "allow_model": False})

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(runtime, "synthesize_news_result", local_synthesis)
    response = ask(browser, new_conversation(browser), question)
    assert response.status_code == 200
    (section,) = response.json()["sections"]
    assert section["_news_discovery"]["status"] == "partial"
    assert article().canonical_url in section["answer"]
    assert "80%" in section["answer"]
    assert section["status"] == status


@pytest.mark.asyncio
async def test_only_missing_listed_topic_is_searched(news):
    from app.contexts.news.domain.models import NewsQueryFocus
    from app.contexts.news.infrastructure.providers import LiveNewsCollector

    question = "Tin FPT về nhà máy và trái phiếu"
    news.save(article("first", text="FPT mở nhà máy mới tại miền Bắc."))
    query = plan_news_query(question, mode="live").model_copy(
        update={
            "search_focus": NewsQueryFocus(
                subject_groups=(("FPT",),),
                required_topic_groups=(("nhà máy",), ("trái phiếu",)),
                require_topic_passage=True,
            ),
        }
    )
    news.collect.return_value = CollectionResult(
        [article("bond", text="FPT công bố kế hoạch phát hành trái phiếu.")], [], {}
    )
    result = await news.run(question, planned=query)
    news.collect.assert_awaited_once()
    target = news.collect.await_args.args[0]
    assert LiveNewsCollector._search_queries(target, question, []) == ["FPT trái phiếu"]
    assert {e["source_document_id"] for e in citations(result)} == {"first", "bond"}
    assert result["status"] == "success"
