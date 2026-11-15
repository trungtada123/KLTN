"""Explicit foreign subject lookup is distinct from default Vietnam macro news."""
from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import plan_news_query, requires_news
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.providers import DiscoveryResult, LiveNewsCollector
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.retrieval import eligible_documents
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID, canonicalize_url
from app.db.models import Base
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

AS_OF = datetime(2026, 11, 8, 10, tzinfo=UTC)


def article(key, title, text, *, country="INT", **changes):
    return NewsDocument(
        id=key, source_id="nvidia", source_name="NVIDIA", source_type="primary",
        canonical_url=f"https://blogs.nvidia.com/blog/{key}", title=title, text=text,
        published_at=AS_OF-timedelta(days=1), first_seen_at=AS_OF-timedelta(hours=1),
        ingested_at=AS_OF-timedelta(hours=1), available_at=AS_OF-timedelta(hours=1),
        country=country, **changes,
    )


def test_explicit_foreign_name_uses_foreign_evidence_without_fabricated_vietnam_link():
    wanted = article("wanted", "NVIDIA introduces research tools", "NVIDIA released network tools.")
    unrelated = article("other", "Apple releases a device", "Apple announced a new product.")
    query = plan_news_query("TIN tức mới nhất của nvidia", context_as_of=AS_OF, mode="live")
    assert query.tickers == [] and query.keywords == ["nvidia"]
    assert eligible_documents(query, [wanted, unrelated])[0] == [wanted]
    assert wanted.country == "INT"


def test_foreign_subject_still_requires_verified_publication_and_actual_knowledge_time():
    no_date = article("unknown-date", "NVIDIA news", "NVIDIA report.").model_copy(
        update={"published_at": None},
    )
    not_known = article("future-capture", "NVIDIA news", "NVIDIA report.").model_copy(
        update={"available_at": AS_OF+timedelta(days=1)},
    )
    query = plan_news_query("Tin NVIDIA mới nhất", context_as_of=AS_OF)
    assert eligible_documents(query, [no_date, not_known])[0] == []


def test_domestic_issuer_and_broad_macro_do_not_admit_unlinked_foreign_news():
    foreign = article("foreign", "Fed interest rates", "Federal Reserve changes interest rates.")
    for question in ("Tin FPT mới nhất", "Tin lãi suất mới nhất", "Tin mới hôm nay"):
        query = plan_news_query(question, context_as_of=AS_OF)
        assert eligible_documents(query, [foreign])[0] == []


def test_nvidia_source_is_selected_by_registry_alias_not_caps_news_framing():
    query = plan_news_query("TIN tức mới nhất của nvidia", context_as_of=AS_OF)
    selected = LiveNewsCollector._search_sources(query, query.question)
    assert SOURCE_BY_ID["nvidia"] in selected
    fpt = plan_news_query("Tin FPT mới nhất", context_as_of=AS_OF)
    assert SOURCE_BY_ID["nvidia"] not in LiveNewsCollector._search_sources(fpt, fpt.question)
    assert SOURCE_BY_ID["nvidia"].country != "VN"
    assert SOURCE_BY_ID["nvidia"].origin_group == "nvidia"
    assert canonicalize_url("https://blogs.nvidia.com/blog/research/") == (
        "https://blogs.nvidia.com/blog/research"
    )


@pytest.mark.parametrize("question", ["NVIDIA có tin gì mới?", "FPT có thông tin gì mới?",
                                     "Apple có cập nhật gì mới?"])
def test_natural_updates_route_to_news_without_requiring_a_domestic_ticker(question):
    assert requires_news(question)


def test_registered_primary_excerpt_can_be_persisted_without_keeping_full_article():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    wanted = article("retained", "NVIDIA research update", "NVIDIA released research tools.",
                     retention="excerpt")
    with Session(engine) as db:
        repository = SqlAlchemyNewsRepository(db)
        repository.save_documents([wanted])
        db.commit()
        stored = repository.load_documents()
        assert len(stored) == 1 and stored[0].text == wanted.text
        assert stored[0].country == "INT" and stored[0].retention == "excerpt"
    with Session(engine) as db:
        with pytest.raises(ValueError, match="excerpt"):
            SqlAlchemyNewsRepository(db).save_documents([
                article(
                    "unapproved-full", "NVIDIA research update", "NVIDIA tools.", retention="full",
                ),
            ])


@pytest.mark.asyncio
async def test_latest_request_framing_does_not_spend_downloads_on_unrelated_news(monkeypatch):
    class NoSearch:
        async def search(self, *_args):
            return [], []

    wanted = DiscoveryResult(
        source_id="nvidia", url="https://blogs.nvidia.com/blog/research",
        title="NVIDIA releases network research tools", summary="NVIDIA tools announcement.",
        published_at=AS_OF-timedelta(days=2),
    )
    unrelated = DiscoveryResult(
        source_id="cafef", url="https://cafef.vn/an-unrelated-story-123.chn",
        title="Những thông tin mới nhất của doanh nghiệp khác", summary="Tin mới nhất hôm nay.",
        published_at=AS_OF-timedelta(hours=1),
    )
    downloaded = []
    collector = LiveNewsCollector(search_provider=NoSearch(), max_articles=2)

    async def feeds(_fetcher, source, _url):
        return [wanted] if source.id == "nvidia" else [unrelated]

    async def download(_fetcher, candidate, *_args, **_kwargs):
        downloaded.append(candidate.url)
        return None

    monkeypatch.setattr(collector, "_feed_candidates", feeds)
    monkeypatch.setattr(collector, "_download_candidate", download)
    query = plan_news_query("TIN tức mới nhất của nvidia", context_as_of=AS_OF, mode="live")
    await collector.collect(query)
    assert downloaded == [wanted.url]
