from datetime import UTC, datetime

import pytest
from app.contexts.market.application.ingestion import ingest_market_snapshot
from app.contexts.market.application.snapshots import publish_market_snapshot
from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
from app.db.models import (
    Base,
    DatasetSnapshotRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from tests.unit.test_market_seed import _seed_module

AS_OF = datetime(2026, 9, 9, 8, tzinfo=UTC)


def _ingested_session() -> tuple[Session, object]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    _seed_module().seed_database(session)
    session.commit()
    result = ingest_market_snapshot(
        session,
        FixtureMarketDataProvider(as_of=AS_OF),
        tickers=["FPT"],
        start=datetime(2026, 9, 8, 8, tzinfo=UTC),
        end=AS_OF,
        retrieved_at=AS_OF,
    )
    return session, result


def test_snapshot_publication_is_idempotent_and_pins_rows() -> None:
    session, result = _ingested_session()
    try:
        first = publish_market_snapshot(
            session,
            snapshot_id="snap-test",
            revision_id=result.revision_id,
            feature_build_id=result.feature_build_id,
            as_of=AS_OF,
        )
        session.commit()
        second = publish_market_snapshot(
            session,
            snapshot_id="snap-test",
            revision_id=result.revision_id,
            feature_build_id=result.feature_build_id,
            as_of=AS_OF,
        )
        assert second.id == first.id
        assert session.scalar(select(DatasetSnapshotRecord.id)) == "snap-test"
    finally:
        session.close()


def test_snapshot_id_cannot_be_reused_for_different_revision() -> None:
    session, result = _ingested_session()
    try:
        publish_market_snapshot(
            session,
            snapshot_id="snap-test",
            revision_id=result.revision_id,
            feature_build_id=result.feature_build_id,
            as_of=AS_OF,
        )
        session.commit()
        other_revision = MarketDataRevisionRecord(
            id="revision-other",
            provider="fixture",
            channel="historical",
            source_hash="a" * 64,
            content_hash="b" * 64,
            retrieved_at=AS_OF,
            availability_policy="fixture",
            status="published",
        )
        session.add(other_revision)
        other_feature_build = MarketFeatureBuildRecord(
            id="feature-other",
            feature_set_version="technical-v1",
            input_revision_set_hash=other_revision.content_hash,
            config_hash="d" * 64,
            code_commit="market-service-v1",
            status="published",
            published_at=AS_OF,
        )
        session.add(other_feature_build)
        session.commit()
        with pytest.raises(ValueError, match="different content"):
            publish_market_snapshot(
                session,
                snapshot_id="snap-test",
                revision_id=other_revision.id,
                feature_build_id=other_feature_build.id,
                as_of=AS_OF,
            )
    finally:
        session.close()


def test_snapshot_rejects_revision_or_feature_build_after_as_of() -> None:
    session, result = _ingested_session()
    try:
        revision = session.get(MarketDataRevisionRecord, result.revision_id)
        feature_build = session.get(MarketFeatureBuildRecord, result.feature_build_id)
        assert revision is not None and feature_build is not None
        revision.retrieved_at = datetime(2026, 9, 9, 8, 0, 1, tzinfo=UTC)
        with pytest.raises(ValueError, match="retrieved after"):
            publish_market_snapshot(
                session,
                snapshot_id="snap-late-revision",
                revision_id=result.revision_id,
                feature_build_id=result.feature_build_id,
                as_of=AS_OF,
            )
        revision.retrieved_at = AS_OF
        feature_build.published_at = datetime(2026, 9, 9, 8, 0, 1, tzinfo=UTC)
        with pytest.raises(ValueError, match="published after"):
            publish_market_snapshot(
                session,
                snapshot_id="snap-late-feature",
                revision_id=result.revision_id,
                feature_build_id=result.feature_build_id,
                as_of=AS_OF,
            )
    finally:
        session.close()


def test_snapshot_rejects_feature_build_from_another_revision() -> None:
    session, result = _ingested_session()
    try:
        feature_build = session.get(MarketFeatureBuildRecord, result.feature_build_id)
        assert feature_build is not None
        feature_build.input_revision_set_hash = "c" * 64
        with pytest.raises(ValueError, match="does not belong"):
            publish_market_snapshot(
                session,
                snapshot_id="snap-mismatched-feature",
                revision_id=result.revision_id,
                feature_build_id=result.feature_build_id,
                as_of=AS_OF,
            )
    finally:
        session.close()
