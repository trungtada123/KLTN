"""News hybrid retrieval keeps exact snapshot identities without archive body scans."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.news.infrastructure.hybrid_archive import HybridArchive
from app.contexts.news.infrastructure.hybrid_dense import model_version
from app.contexts.news.infrastructure.models import (
    NewsSyncRecord,
    SnapshotNewsDocumentRecord,
    SourceDocumentRecord,
)
from app.contexts.news.infrastructure.providers import (
    DiscoveryResult,
    LiveNewsCollector,
    _event_lineage,
)
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.db.models import Base
from sqlalchemy import create_engine, event, update
from sqlalchemy.orm import Session

NOW = datetime(2026, 10, 2, 12, tzinfo=UTC)


@pytest.fixture
def archive():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield HybridArchive(db)
    engine.dispose()


def doc(key, hours=1, body=None, *, url=None, ticker="FPT", **extra):
    time = NOW - timedelta(hours=hours)
    return NewsDocument(
        id=key,
        source_id="cafef",
        source_name="CafeF",
        source_type="media",
        canonical_url=f"https://cafef.vn/{url or key}-article.chn",
        title=f"{ticker} công bố thông tin",
        text=body or f"{ticker} thông báo nội dung số {key}.",
        published_at=time,
        first_seen_at=time,
        ingested_at=time,
        available_at=time,
        tickers=[ticker],
        retention="excerpt",
        **extra,
    )


def question(**changes):
    return NewsQuery(
        question="FPT ký hợp đồng tại Đà Nẵng trị giá 759 tỷ đồng",
        tickers=["FPT"],
        as_of=NOW,
        window_start=NOW - timedelta(days=4),
        window_end=NOW,
        explicit_window=True,
        semantic_ranking=True,
    ).model_copy(update=changes)


def test_entire_scope_precedes_limit_and_only_missing_bodies_are_fetched(archive):
    target = doc("old", 70, "FPT ký hợp đồng tại Đà Nẵng trị giá 759 tỷ đồng.")
    archive.save_documents([target, *(doc(str(i), i + 1) for i in range(40))])
    body_reads = []

    def count_reads(conn, cursor, sql, *args):
        if any(c[0] in {"text", "source_documents_text"} for c in cursor.description or ()):
            body_reads.append(sql)

    event.listen(
        archive.session.get_bind(),
        "after_cursor_execute",
        count_reads,
    )
    assert len(archive.load_documents()) == 41
    sid = archive.freeze_snapshot(NOW)
    assert len(archive.load_documents(sid)) == 41
    assert len(archive.candidates(question(), sid)) == 41
    assert archive.lexical(question(), sid, limit=1) == ["old"]
    assert not archive.indexed(["old"])
    assert archive.hydrate(sid, ["old"], sources={"old": target.text})[0].text == target.text
    assert not body_reads
    archive.session.commit()
    assert archive.hydrate(sid, ["old"], sources={"old": "corrupt"})[0].text == target.text
    assert len(body_reads) == 1
    assert SqlAlchemyNewsRepository(archive.session).freeze_snapshot(NOW) == sid


def test_issuer_source_date_revision_and_pinned_boundaries(archive):
    archive.save_documents(
        [
            doc("old", 30, url="same"),
            doc("foreign", ticker="HPG"),
            doc("future", -1),
            doc("right-edge", 0),
            doc("left-edge", 96),
            doc("too-early", 97),
        ]
    )
    sid = archive.freeze_snapshot(NOW)
    archive.save_documents([doc("correction", 10, url="same", supersedes=["old"])])
    later = archive.freeze_snapshot(NOW)
    assert sid != later
    assert {d.id for d in archive.candidates(question(), sid)} == {"old", "left-edge"}
    assert {d.id for d in archive.candidates(question(), later)} == {"correction", "left-edge"}
    assert not archive.candidates(question(source_ids=("vnexpress",)), later)
    assert not archive.candidates(question(window_basis="update"), later)
    with pytest.raises(ValueError):
        archive.hydrate(sid, ["correction"])
    with pytest.raises(ValueError):
        archive.freeze_snapshot(NOW, ["future"])


def test_event_pinning_and_snapshot_integrity(archive):
    original = doc("before", 30, "FPT hoàn thành ký hợp đồng.", event_id="signed")
    archive.save_documents([original])
    sid = archive.freeze_snapshot(NOW)
    archive.save_documents(
        [
            original.model_copy(
                update={
                    "annotation_known_at": NOW - timedelta(hours=2),
                    "event_status": "completed",
                    "event_status_quote": "hoàn thành ký hợp đồng",
                }
            )
        ]
    )
    latest = archive.freeze_snapshot(NOW)
    assert sid != latest
    assert archive.hydrate(sid, [original.id])[0].event_status == "unknown"
    assert archive.hydrate(latest, [original.id])[0].event_status == "completed"
    assert archive.candidates(question(), latest)[0].event_status == "completed"
    archive.session.execute(
        update(SnapshotNewsDocumentRecord)
        .where(SnapshotNewsDocumentRecord.snapshot_id == sid)
        .values(content_hash="0" * 64)
    )
    with pytest.raises(ValueError, match="manifest"):
        archive.candidates(question(), sid)


def test_live_reuse_and_policy_linkage_materialize_only_matches(archive, monkeypatch):
    saved = doc("saved", 3, "FPT công bố thông tin theo Thông tư 12/2025/TT-BTC.")
    archive.save_documents([saved, doc("unrelated")])
    archive.session.commit()
    metadata = archive.load_documents()
    archive.session.commit()
    collector = LiveNewsCollector()
    record = SimpleNamespace(
        payload=collector._article_cache_payload(),
        content_hash=saved.source_content_hash,
        checked_at=datetime.now(UTC),
    )
    monkeypatch.setattr(collector.fetch_cache, "get", lambda *args: record)
    hit = collector._fresh_existing_article(
        DiscoveryResult(saved.source_id, saved.canonical_url, saved.title), metadata
    )
    assert isinstance(hit, NewsDocument)
    assert hit.text == saved.text
    assert _event_lineage(
        "https://cafef.vn/other-article.chn", "Căn cứ Thông tư 12/2025/TT-BTC.", b"", metadata, []
    )[1] == [saved.id]
    assert not archive.session.in_transaction()


def test_only_active_embedding_version_and_valid_content(archive):
    archive.save_documents([doc("current"), doc("previous")])
    sid = archive.freeze_snapshot(NOW)
    for key, version in [("current", model_version()), ("previous", "old-model")]:
        archive.session.add(
            NewsSyncRecord(
                document_id=key,
                model_version=version,
                status="complete",
                indexed_at=NOW,
                attempts=1,
                next_attempt_at=NOW,
            )
        )
    archive.session.flush()
    assert archive.indexed(["current", "previous"]) == {"current"}
    archive.session.execute(update(SourceDocumentRecord).values(text="corrupt"))
    with pytest.raises(ValueError, match="hash"):
        archive.hydrate(sid, ["current"])


def test_current_assertion_and_query_time_do_not_resurrect_superseded_news(archive):
    older = doc("plan", 50, "FPT dự kiến phát hành trái phiếu.", event_id="bond")
    new = doc(
        "cancelled",
        2,
        "FPT hủy phát hành trái phiếu.",
        event_id="bond",
        event_status="cancelled",
        event_status_quote="FPT hủy phát hành trái phiếu.",
    )
    archive.save_documents([older, new])
    sid = archive.freeze_snapshot(NOW)
    assert [item.id for item in archive.candidates(question(), sid)] == ["cancelled"]
    before = NOW - timedelta(hours=4)
    assert [
        item.id for item in archive.candidates(question(as_of=before, window_end=before), sid)
    ] == ["plan"]


def test_empty_snapshot_stays_empty_and_unicode_offsets_survive_hydration(archive):
    empty = archive.freeze_snapshot(NOW)
    saved = doc("fresh", body="📰 Tin mới. Chủ tịch FPT ký hợp đồng ở Đà Nẵng.")
    archive.save_documents([saved])
    full = archive.freeze_snapshot(NOW)
    assert not archive.candidates(question(), empty)
    assert not archive.lexical(question(), empty)
    selected = archive.hydrate(full, [saved.id], sources={saved.id: saved.text})[0]
    offset = saved.text.index("Đà Nẵng")
    assert selected.text[offset : offset + 7] == "Đà Nẵng"


def test_untagged_issuer_from_headline_preserves_snapshot(archive):
    from app.contexts.news.application.planner import resolve_tickers

    title = "Vietjet mở đường bay mới"
    assert resolve_tickers(title) == ["VJC"]
    assert "VJC" not in resolve_tickers("Thai Vietjet Air mở đường bay mới")
    assert "VIC" not in resolve_tickers("VinFast bàn giao xe")
    old = doc("missing", body=title).model_copy(update={"title": title, "tickers": []})
    explicit = doc("other", ticker="HPG").model_copy(update={"title": title})
    archive.save_documents([old, explicit])
    sid = archive.freeze_snapshot(NOW)
    q = question(tickers=["VJC"], question="Vietjet mở đường bay nào?")
    assert [item.id for item in archive.candidates(q, sid)] == ["missing"]
    by_event = q.model_copy(update={"keywords": ["vjc"], "question": "Vietjet mở đường bay nào?"})
    assert archive.lexical(by_event, sid) == ["missing"]
    assert archive.hydrate(sid, ["missing"], sources={})[0].tickers == ["VJC"]
    assert archive.freeze_snapshot(NOW) == sid
    assert not next(d for d in archive.load_documents(sid) if d.id == "missing").tickers


def test_quarterly_metric_versus_publication_date():
    from app.contexts.news.application.planner import news_saved_reporting_quarter as period

    for prompt in ("Quý III năm 2026 hãng bàn giao bao nhiêu xe?", "Sản lượng quý 3/2026?"):
        start, end = period(prompt)
        assert (start.isoformat(), end.isoformat()) == ("2026-07-01", "2026-09-30")
    for prompt in (
        "Tin đăng trong quý III/2026 về sản lượng",
        "Bài công bố quý 3/2026 về doanh thu",
        "Tính đến cuối quý III/2026 bàn giao bao nhiêu?",
        "So sánh sản lượng quý II/2026 và quý III/2026",
    ):
        assert period(prompt) is None


def test_metric_and_action_displace_unrelated_ranked_offsets():
    from app.contexts.news.application.service import _select_quotes

    for prompt, lead, answer in (
        ("Quý III năm 2026 hãng bàn giao bao nhiêu xe?",
         "Quý II/2026, hãng bàn giao 600 xe.", "Quý III/2026, hãng bàn giao 850 xe."),
        ("FPT giới thiệu gì tại diễn đàn?", "Diễn đàn thúc đẩy hợp tác.",
         "FPT giới thiệu hệ thống quản lý văn bản điện tử."),
    ):
        article = doc("article", body=lead + " " + answer)
        q = question(question=prompt, tickers=["FPT"] if "FPT" in prompt else [])
        spans = _select_quotes(article, q, limit=1, semantic_offsets=(0,))
        assert spans and spans[0][2] == answer
        assert article.text[spans[0][0]:spans[0][1]] == answer


def test_quarter_window_obeys_publication_and_knowledge_cutoffs():
    from datetime import UTC, datetime

    from app.contexts.news.application.planner import _date_bounds

    now = datetime(2026, 12, 13, tzinfo=UTC)
    end = datetime(2026, 9, 30, 17, tzinfo=UTC)
    q = "Quý III năm 2026, hãng bàn giao bao nhiêu xe?"
    assert _date_bounds(q, None, now)[1] == now
    assert _date_bounds(q, None, end)[1] == end
    assert _date_bounds("Tin đăng trong quý 3/2026 về sản lượng", None, now)[1] == end
    assert _date_bounds("Tính đến cuối quý III/2026 bàn giao bao nhiêu?", None, now)[1] == end


def test_late_quarterly_article_cannot_substitute_revenue_for_deliveries():
    from app.contexts.news.application.service import _select_quotes

    q = question(question="Quý III năm 2026 hãng bàn giao bao nhiêu xe?", tickers=[])
    article = doc("other-metric", body=(
        "Quý III/2026, doanh thu đạt 200 tỷ đồng. Quý II/2026 hãng bàn giao 600 xe."
    ))
    assert not _select_quotes(article, q, semantic_offsets=(0,))
