"""Durable Market scope controls use a small technical SQLite source seed."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from app.contexts.market.application.data_catalog import MarketDataScope
from app.contexts.query.infrastructure.market_scope_store import (
    PINNED_SCOPE_LIMITATIONS,
    load_market_query_scope,
    publish_market_query_scope,
)
from app.db.models import (
    Base,
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketQueryScopeRecord,
    PriceBarRecord,
    QuoteEventRecord,
    SnapshotMarketRevisionRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.orm import Session


def day(number):
    return datetime(2025, 3, number, 10, tzinfo=UTC)


@pytest.fixture
def seeded():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            InstrumentRecord(
                id="instrument-a",
                ticker="AAA",
                exchange="HOSE",
                company_name="Example A",
                sector="test",
                currency="VND",
                active=True,
            )
        )
        session.add(
            UniverseVersionRecord(
                id="universe-a",
                slug="test-universe",
                version=1,
                effective_at=day(1),
                criteria_json={"criterion": "technical seed"},
                content_hash="universe-content-a",
                status="published",
            )
        )
        session.add(
            MarketDataRevisionRecord(
                id="revision-a",
                provider="technical-source",
                channel="historical",
                source_hash="source-a",
                content_hash="revision-content-a",
                retrieved_at=day(4),
                availability_policy="receipt_time",
                status="published",
            )
        )
        session.flush()
        session.add(
            UniverseMembershipRecord(
                universe_version_id="universe-a",
                instrument_id="instrument-a",
                rank=1,
                inclusion_reason="technical seed",
            )
        )
        session.add(
            PriceBarRecord(
                id=1,
                revision_id="revision-a",
                instrument_id="instrument-a",
                timeframe="1D",
                ts=day(2),
                open=10,
                high=12,
                low=9,
                close=11,
                volume=100,
                value=1100,
                adjustment_type="unadjusted",
                timezone="Asia/Ho_Chi_Minh",
                available_at=day(4),
            )
        )
        session.add(
            MarketFeatureBuildRecord(
                id="build-a",
                feature_set_version="test-v1",
                input_revision_set_hash="revision-content-a",
                config_hash="config-a",
                code_commit="technical-test",
                published_at=day(5),
                status="published",
            )
        )
        session.flush()
        session.add(
            MarketFeatureRecord(
                id=1,
                feature_build_id="build-a",
                instrument_id="instrument-a",
                timeframe="1D",
                ts=day(2),
                sma20=11,
                available_at=day(5),
            )
        )
        session.add(
            QuoteEventRecord(
                id=1,
                event_id="live-quote",
                provider="technical-source",
                revision_id=None,
                instrument_id="instrument-a",
                event_time=day(3),
                price=12,
                volume=10,
                channel="matched_trade",
                available_at=day(4),
            )
        )
        session.commit()
        scope = MarketDataScope(
            as_of=day(6),
            providers=("technical-source",),
            revision_ids=("revision-a",),
            feature_build_ids=("build-a",),
            universe_id="universe-a",
        )
        yield session, scope
    engine.dispose()


def test_publish_roundtrip_is_durable_idempotent_and_keeps_explicit_observation_limits(seeded):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    session.commit()
    session.expunge_all()
    loaded = load_market_query_scope(session, snapshot_id)
    assert loaded == replace(scope, snapshot_id=snapshot_id)
    assert not loaded.include_unrevisioned_observations
    assert publish_market_query_scope(session, scope) == snapshot_id
    assert publish_market_query_scope(session, loaded) == snapshot_id
    assert session.scalar(select(func.count()).select_from(DatasetSnapshotRecord)) == 1
    manifest = session.get(MarketQueryScopeRecord, snapshot_id).manifest
    assert manifest["universe_id"] == "universe-a"
    assert manifest["membership_count"] == 1
    assert manifest["source_rows"]["price_bars"]["row_count"] == 1
    assert manifest["source_rows"]["quote_events"]["row_count"] == 0
    assert manifest["observation_bounds"]["limitations"] == list(PINNED_SCOPE_LIMITATIONS)


def test_canonical_id_does_not_depend_on_provider_or_revision_order(seeded):
    session, scope = seeded
    first = publish_market_query_scope(session, scope)
    second = publish_market_query_scope(
        session,
        replace(
            scope,
            providers=("technical-source", "technical-source"),
            revision_ids=("revision-a", "revision-a"),
        ),
    )
    assert first == second


def test_new_backdated_universe_and_revisions_never_change_old_pins(seeded):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    session.add(
        UniverseVersionRecord(
            id="universe-new",
            slug="test-universe",
            version=2,
            effective_at=day(1),
            criteria_json={},
            content_hash="new-universe-content",
            status="published",
        )
    )
    session.add(
        MarketDataRevisionRecord(
            id="revision-new",
            provider="technical-source",
            channel="historical",
            source_hash="source-new",
            content_hash="revision-new-content",
            retrieved_at=day(3),
            availability_policy="receipt_time",
            status="published",
        )
    )
    session.flush()
    loaded = load_market_query_scope(session, snapshot_id)
    assert loaded.universe_id == "universe-a"
    assert loaded.revision_ids == ("revision-a",)
    assert loaded.as_of == day(6)


@pytest.mark.parametrize("requested", [day(5), datetime(2025, 3, 6, 9, tzinfo=UTC)])
def test_snapshot_from_the_future_cannot_satisfy_an_earlier_requested_asof(seeded, requested):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    with pytest.raises(ValueError, match="earlier"):
        load_market_query_scope(session, snapshot_id, as_of=requested)


def test_later_asof_cannot_advance_a_pinned_scope_and_naive_asof_is_rejected(seeded):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    assert load_market_query_scope(session, snapshot_id, as_of=day(9)).as_of == day(6)
    with pytest.raises(ValueError, match="timezone-aware"):
        load_market_query_scope(session, snapshot_id, as_of=day(9).replace(tzinfo=None))


def test_legacy_snapshot_is_not_given_an_invented_universe_mapping(seeded):
    session, scope = seeded
    session.add(
        DatasetSnapshotRecord(
            id="legacy",
            slug="old-market",
            version=1,
            as_of=day(6),
            content_hash="old-content",
            status="published",
            created_at=day(6),
        )
    )
    session.flush()
    with pytest.raises(LookupError, match="legacy universe is unknown"):
        load_market_query_scope(session, "legacy")
    with pytest.raises(LookupError):
        publish_market_query_scope(session, replace(scope, snapshot_id="legacy"))
    assert session.get(MarketQueryScopeRecord, "legacy") is None


@pytest.mark.parametrize(
    "model, identity, field, value",
    [
        (UniverseVersionRecord, "universe-a", "status", "draft"),
        (UniverseVersionRecord, "universe-a", "effective_at", day(9)),
        (MarketDataRevisionRecord, "revision-a", "provider", "another-source"),
        (MarketDataRevisionRecord, "revision-a", "status", "draft"),
        (MarketDataRevisionRecord, "revision-a", "retrieved_at", day(9)),
        (MarketFeatureBuildRecord, "build-a", "status", "draft"),
        (MarketFeatureBuildRecord, "build-a", "published_at", day(9)),
        (MarketFeatureBuildRecord, "build-a", "input_revision_set_hash", "unrelated-input"),
    ],
)
def test_publication_requires_eligible_universe_revisions_and_builds(
    seeded, model, identity, field, value
):
    session, scope = seeded
    setattr(session.get(model, identity), field, value)
    session.flush()
    with pytest.raises(ValueError):
        publish_market_query_scope(session, scope)


def test_build_basis_must_match_the_pinned_adjustment(seeded):
    session, scope = seeded
    with pytest.raises(ValueError, match="adjustment-incompatible"):
        publish_market_query_scope(session, replace(scope, adjustment_type="adjusted"))


@pytest.mark.parametrize(
    "model, identity, field, value",
    [
        (InstrumentRecord, "instrument-a", "currency", "USD"),
        (UniverseVersionRecord, "universe-a", "content_hash", "changed-universe"),
        (MarketDataRevisionRecord, "revision-a", "content_hash", "changed-revision"),
        (MarketFeatureBuildRecord, "build-a", "config_hash", "changed-config"),
        (PriceBarRecord, 1, "close", 10),
        (MarketFeatureRecord, 1, "sma20", 999),
    ],
)
def test_load_detects_mutated_pinned_metadata_or_observation_values(
    seeded, model, identity, field, value
):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    setattr(session.get(model, identity), field, value)
    session.flush()
    with pytest.raises(ValueError):
        load_market_query_scope(session, snapshot_id)


def test_load_detects_backdated_rows_added_to_an_existing_pinned_revision(seeded):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    session.add(
        PriceBarRecord(
            id=2,
            revision_id="revision-a",
            instrument_id="instrument-a",
            timeframe="1D",
            ts=day(3),
            open=15,
            high=15,
            low=15,
            close=15,
            volume=100,
            adjustment_type="unadjusted",
            timezone="Asia/Ho_Chi_Minh",
            available_at=day(4),
        )
    )
    session.flush()
    with pytest.raises(ValueError, match="source content changed"):
        load_market_query_scope(session, snapshot_id)


def test_late_or_unrevisioned_observation_changes_do_not_claim_to_belong_to_pin(seeded):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    session.get(QuoteEventRecord, 1).price = 200
    session.add(
        PriceBarRecord(
            id=2,
            revision_id="revision-a",
            instrument_id="instrument-a",
            timeframe="1D",
            ts=day(3),
            open=15,
            high=15,
            low=15,
            close=15,
            volume=100,
            adjustment_type="unadjusted",
            timezone="Asia/Ho_Chi_Minh",
            available_at=day(9),
        )
    )
    session.flush()
    assert load_market_query_scope(session, snapshot_id).snapshot_id == snapshot_id


def test_membership_and_association_tampering_are_rejected(seeded):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    membership = session.get(UniverseMembershipRecord, ("universe-a", "instrument-a"))
    membership.rank = 9
    session.flush()
    with pytest.raises(ValueError, match="members or source content changed"):
        load_market_query_scope(session, snapshot_id)
    membership.rank = 1
    session.execute(
        delete(SnapshotMarketRevisionRecord).where(
            SnapshotMarketRevisionRecord.snapshot_id == snapshot_id,
        )
    )
    session.flush()
    with pytest.raises(ValueError, match="associations changed"):
        load_market_query_scope(session, snapshot_id)


@pytest.mark.parametrize("target", ["manifest", "snapshot_hash", "cutoff", "publication"])
def test_manifest_hash_and_linked_snapshot_contract_are_checked(seeded, target):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    if target == "manifest":
        stored = session.get(MarketQueryScopeRecord, snapshot_id)
        altered = deepcopy(stored.manifest)
        altered["providers"] = ["other-source"]
        stored.manifest = altered
    else:
        snapshot = session.get(DatasetSnapshotRecord, snapshot_id)
        setattr(
            snapshot,
            {"snapshot_hash": "content_hash", "cutoff": "as_of", "publication": "status"}[target],
            {"snapshot_hash": "different", "cutoff": day(7), "publication": "draft"}[target],
        )
    session.flush()
    with pytest.raises(ValueError):
        load_market_query_scope(session, snapshot_id)


def test_missing_pinned_entities_fail_instead_of_silently_shrinking_the_scope(seeded):
    session, scope = seeded
    with pytest.raises(ValueError, match="missing or ineligible"):
        publish_market_query_scope(session, replace(scope, revision_ids=("not-found",)))
    with pytest.raises(ValueError, match="builds are missing"):
        publish_market_query_scope(session, replace(scope, feature_build_ids=("not-found",)))


def test_repeated_load_does_not_trust_cached_universe_or_source_metadata(seeded):
    session, scope = seeded
    snapshot_id = publish_market_query_scope(session, scope)
    # Keep ORM objects alive while bypassing the unit of work, as an external
    # writer would. The verifier must re-read metadata, not reuse cached fields.
    universe = session.get(UniverseVersionRecord, "universe-a")
    revision = session.get(MarketDataRevisionRecord, "revision-a")
    load_market_query_scope(session, snapshot_id)
    session.execute(
        text(
            "UPDATE universe_versions SET content_hash = 'external-change' WHERE id = 'universe-a'"
        )
    )
    assert universe.content_hash == "universe-content-a"
    with pytest.raises(ValueError, match="source content changed"):
        load_market_query_scope(session, snapshot_id)
    session.execute(
        text(
            "UPDATE universe_versions SET content_hash = 'universe-content-a' "
            "WHERE id = 'universe-a'"
        )
    )
    session.execute(
        text("UPDATE market_data_revisions SET channel = 'external-change' WHERE id = 'revision-a'")
    )
    assert revision.channel == "historical"
    with pytest.raises(ValueError, match="source content changed"):
        load_market_query_scope(session, snapshot_id)
