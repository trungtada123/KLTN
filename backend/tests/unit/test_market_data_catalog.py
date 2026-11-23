from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.contexts.market.application.data_catalog import (
    DAILY_TIMEFRAME,
    PUBLIC_MODELS,
    SSI_UNIVERSE_SLUG,
    MarketDataScope,
    build_data_catalog,
    canonical_timeframe,
    market_coverage,
    metric_spec,
    render_query_dictionary,
    resolve_market_scope,
    validate_aggregation,
    validate_database_schema,
)
from app.contexts.market.application.service import calculate_technicals
from app.contexts.market.application.snapshots import publish_market_snapshot
from app.contexts.market.domain.models import PriceBar
from app.db.models import (
    Base,
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketFullSnapshotRecord,
    MarketFundamentalRecord,
    PriceBarRecord,
    QuoteEventRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def day(number: int) -> datetime:
    return datetime(2026, 11, number, 10, tzinfo=UTC)


@pytest.fixture
def market_session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            InstrumentRecord(
                id="instrument-a",
                ticker="AAA",
                exchange="HOSE",
                company_name="Test A",
                sector="test",
                currency="VND",
            )
        )
        session.add(
            InstrumentRecord(
                id="instrument-b",
                ticker="BBB",
                exchange="HNX",
                company_name="Test B",
                sector="test",
                currency="VND",
            )
        )
        session.add(
            UniverseVersionRecord(
                id="universe",
                slug=SSI_UNIVERSE_SLUG,
                version=1,
                effective_at=day(1),
                criteria_json={},
                content_hash="u",
                status="published",
            )
        )
        session.flush()
        session.add(
            UniverseMembershipRecord(
                universe_version_id="universe",
                instrument_id="instrument-a",
                rank=1,
                inclusion_reason="test",
            )
        )
        for name, received, status, provider in (
            ("old", day(3), "published", "test-source"),
            ("new", day(5), "published", "test-source"),
            ("late", day(9), "published", "test-source"),
            ("staged", day(5), "staged", "test-source"),
            ("foreign", day(5), "published", "other-source"),
        ):
            session.add(
                MarketDataRevisionRecord(
                    id=name,
                    provider=provider,
                    channel="historical",
                    source_hash=f"source-{name}",
                    content_hash=f"content-{name}",
                    retrieved_at=received,
                    availability_policy="provider_available_at",
                    status=status,
                )
            )
        session.flush()
        for index, (revision, timestamp, close, available) in enumerate(
            (
                ("old", day(1), 100, day(3)),
                ("old", day(2), 110, day(3)),
                ("new", day(2), 120, day(5)),
                ("late", day(2), 130, day(9)),
                ("staged", day(2), 140, day(5)),
                ("foreign", day(2), 150, day(5)),
                ("new", day(7), 160, day(7)),
            ),
            start=1,
        ):
            session.add(
                PriceBarRecord(
                    id=index,
                    revision_id=revision,
                    instrument_id="instrument-a",
                    timeframe=DAILY_TIMEFRAME,
                    ts=timestamp,
                    open=close,
                    high=close,
                    low=close,
                    close=close,
                    volume=100,
                    value=None,
                    timezone="Asia/Ho_Chi_Minh",
                    adjustment_type="unadjusted",
                    available_at=available,
                )
            )
        for name, revision, published in (
            ("build-old", "old", day(3)),
            ("build-new", "new", day(5)),
        ):
            session.add(
                MarketFeatureBuildRecord(
                    id=name,
                    feature_set_version="test-v1",
                    input_revision_set_hash=f"content-{revision}",
                    config_hash="cfg",
                    code_commit="unit-test",
                    status="published",
                    published_at=published,
                )
            )
        session.flush()
        session.add_all(
            [
                MarketFeatureRecord(
                    id=1,
                    feature_build_id="build-old",
                    instrument_id="instrument-a",
                    timeframe="1D",
                    ts=day(1),
                    sma20=100,
                    available_at=day(3),
                ),
                MarketFeatureRecord(
                    id=2,
                    feature_build_id="build-new",
                    instrument_id="instrument-a",
                    timeframe="1D",
                    ts=day(2),
                    sma20=None,
                    available_at=day(5),
                ),
                QuoteEventRecord(
                    id=1,
                    event_id="q1",
                    provider="test-source",
                    revision_id=None,
                    instrument_id="instrument-a",
                    event_time=day(2),
                    price=120,
                    volume=1000,
                    channel="daily_summary_snapshot",
                    available_at=day(3),
                ),
                QuoteEventRecord(
                    id=2,
                    event_id="q2",
                    provider="other-source",
                    revision_id=None,
                    instrument_id="instrument-a",
                    event_time=day(3),
                    price=130,
                    volume=2000,
                    channel="realtime",
                    available_at=day(3),
                ),
                MarketFundamentalRecord(
                    id="fundamental",
                    provider="test-source",
                    revision_id="old",
                    instrument_id="instrument-a",
                    as_of=day(1),
                    revision_hash="f",
                    market_cap=None,
                    pe=Decimal("12.5"),
                    available_at=day(3),
                ),
            ]
        )
        session.commit()
        yield session
    engine.dispose()


def scope(session, **kwargs):
    return resolve_market_scope(session, providers=["test-source"], as_of=day(6), **kwargs)


def test_public_catalog_is_generated_from_orm_without_private_tables():
    catalog = build_data_catalog()
    assert set(catalog["tables"]) == set(PUBLIC_MODELS)
    assert not (
        {"users", "provider_credentials", "portfolio_transactions"} & catalog["tables"].keys()
    )
    assert catalog["tables"]["instruments"]["grain"] == ["exchange", "ticker"]
    close = catalog["tables"]["price_bars"]["columns"]["close"]
    assert close["type"]["precision"] == 24
    assert close["type"]["scale"] == 6
    assert close["nullable"] is False
    assert catalog["tables"]["market_fundamentals"]["columns"]["pe"]["nullable"] is True
    assert catalog["tables"]["price_bars"]["columns"]["instrument_id"]["foreign_keys"] == [
        "instruments.id"
    ]
    assert catalog["sha256"] == build_data_catalog()["sha256"]


def test_catalog_for_a_metric_includes_only_its_table_and_required_public_context():
    catalog = build_data_catalog(metrics=["price_bars.volume"])
    assert set(catalog["tables"]) == {"instruments", "price_bars", "market_data_revisions"}
    assert set(catalog["metrics"]) == {"price_bars.volume"}
    with pytest.raises(ValueError, match="known"):
        build_data_catalog(metrics=["credentials.secret"])


def test_prompt_dictionary_retains_semantics_and_private_boundary():
    dictionary = render_query_dictionary()
    for required in (
        "PostgreSQL",
        "'1D'",
        "NUMERIC(24, 6)",
        "exchange+ticker",
        "already scaled to percent",
        "do not SUM successive observations",
        "provider_credentials",
        "portfolio_snapshots",
        "không được truy vấn",
    ):
        assert required in dictionary
    selected = render_query_dictionary(tables=["instruments", "price_bars"])
    assert "price_bars.volume:" in selected
    assert "quote_events.price:" not in selected
    assert "market_fundamentals.pe:" not in selected
    assert len(selected) < len(dictionary)
    for tables in ([], ["users"], ["price_bars", "users"]):
        with pytest.raises(ValueError, match="public Market"):
            render_query_dictionary(tables=tables)


def test_actual_database_schema_is_verified(market_session):
    report = validate_database_schema(market_session.get_bind())
    assert report["status"] == "PASS", report
    assert report["errors"] == []
    assert report["dialect"] == "sqlite"


def test_schema_drift_is_reported_without_listing_private_tables():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE instruments (id TEXT PRIMARY KEY, ticker TEXT)")
        connection.exec_driver_sql("CREATE TABLE private_secret (key TEXT)")
    report = validate_database_schema(engine)
    assert report["status"] == "FAIL"
    assert "price_bars: missing table" in report["errors"]
    assert "instruments.exchange: missing column" in report["errors"]
    assert "private_secret" not in str(report)


@pytest.mark.parametrize("value", ["1d", "1D", "daily", " DAY "])
def test_canonical_daily_timeframe(value):
    assert canonical_timeframe(value) == "1D"


def test_unsupported_timeframe_is_not_silently_treated_as_daily():
    with pytest.raises(ValueError, match="Unsupported"):
        canonical_timeframe("1m")


def test_volume_aggregation_depends_on_source_grain():
    validate_aggregation("volume", "sum", table="price_bars")
    validate_aggregation("quote_events.volume", "latest")
    with pytest.raises(ValueError, match="not valid"):
        validate_aggregation("quote_events.volume", "sum")
    with pytest.raises(ValueError, match="ambiguous"):
        metric_spec("volume")


def test_percentage_and_indicator_semantics_define_scale_and_history():
    returns = metric_spec("return_1d")
    assert returns.unit == "percent"
    assert "already scaled" in returns.meaning
    assert dict(returns.parameters)["required_bars"] == 2
    volatility = metric_spec("volatility20")
    assert dict(volatility.parameters) == {
        "return_window": 20,
        "annualization_sessions": 252,
        "required_bars": 21,
    }
    assert metric_spec("sma200").nullable_means.startswith("unavailable")
    with pytest.raises(ValueError, match="unknown"):
        metric_spec("sma10")


def test_feature_implementation_matches_the_declared_scale_with_independent_numbers():
    bars = [
        PriceBar(
            ticker="AAA",
            timestamp=day(index),
            open=Decimal(close),
            high=Decimal(close),
            low=Decimal(close),
            close=Decimal(close),
            volume=100,
            available_at=day(index),
        )
        for index, close in enumerate([100] * 20 + [101], start=1)
    ]
    values = calculate_technicals(bars)
    assert values.return_1d == Decimal("1")
    assert values.sma20 == Decimal("100.05")
    # Nineteen zero returns and one 0.01 return have population variance
    # 0.00000475. Annualized percent is sqrt(variance * 252) * 100.
    expected_volatility = (Decimal("0.00000475") * 252).sqrt() * 100
    assert abs(values.volatility20 - expected_volatility) < Decimal("1e-20")


def test_scope_prefers_whole_market_but_respects_explicit_legacy_scope(market_session):
    market_session.add(
        UniverseVersionRecord(
            id="full-old",
            slug="ssi-market-all",
            version=1,
            effective_at=day(2),
            criteria_json={},
            content_hash="full-old",
            status="published",
        )
    )
    market_session.commit()
    assert scope(market_session).universe_id == "full-old"
    assert scope(market_session, universe_slug=SSI_UNIVERSE_SLUG).universe_id == "universe"


def test_full_snapshot_uses_pinned_universe_after_new_listing_discovery(market_session):
    for version in (1, 2):
        market_session.add(
            UniverseVersionRecord(
                id=f"full-{version}",
                slug="ssi-market-all",
                version=version,
                effective_at=day(version),
                criteria_json={},
                content_hash=f"full-{version}",
                status="published",
            )
        )
    publish_market_snapshot(
        market_session,
        snapshot_id="pinned-full",
        revision_id="old",
        feature_build_id="build-old",
        as_of=day(3),
    )
    market_session.add(
        MarketFullSnapshotRecord(snapshot_id="pinned-full", universe_id="full-1", manifest={})
    )
    market_session.commit()
    assert scope(market_session, snapshot_id="pinned-full").universe_id == "full-1"


def test_scope_does_not_include_staged_future_or_foreign_revisions(market_session):
    selected = scope(market_session)
    assert selected.revision_ids == ("new", "old")
    assert selected.feature_build_ids == ("build-new", "build-old")
    assert selected.universe_id == "universe"
    assert selected.as_of == day(6)


def test_scope_requires_explicit_provider_and_aware_cutoff(market_session):
    with pytest.raises(ValueError, match="explicit provider"):
        resolve_market_scope(market_session, providers=[])
    with pytest.raises(ValueError, match="timezone-aware"):
        resolve_market_scope(market_session, providers=["test-source"], as_of=datetime(2026, 11, 6))
    with pytest.raises(LookupError, match="universe"):
        resolve_market_scope(
            market_session, providers=["test-source"], as_of=day(6), universe_slug="wrong-universe"
        )


def test_coverage_deduplicates_revisions_and_enforces_knowledge_boundary(market_session):
    report = market_coverage(
        market_session, scope(market_session), tickers=["AAA"], required_bars=3
    )
    item = report["items"][0]
    assert item["raw_revision_bar_count"] == 3
    assert item["bar_count"] == 2
    assert item["bar_end"] == day(2).isoformat()
    assert item["latest_bar_received_at"] == day(5).isoformat()
    assert item["enough_bars"] is False
    assert item["quote_count"] == 1
    assert item["latest_quote_channel"] == "daily_summary_snapshot"


def test_latest_null_metric_is_missing_not_replaced_by_earlier_value(market_session):
    item = market_coverage(market_session, scope(market_session))["items"][0]
    assert item["feature_metrics"]["market_features.sma20"] is False
    assert item["feature_metrics"]["market_features.sma200"] is False
    assert item["fundamental_metrics"]["market_fundamentals.pe"] is True
    assert item["fundamental_metrics"]["market_fundamentals.market_cap"] is False
    assert item["feature_build_id"] == "build-new"


def test_catalog_universe_and_requested_interval_are_preserved(market_session):
    report = market_coverage(
        market_session,
        scope(market_session),
        tickers=["AAA", "BBB", "ZZZ"],
        start=day(4),
        end=day(6),
        required_bars=1,
    )
    assert report["missing_tickers"] == ["BBB", "ZZZ"]
    assert len(report["items"]) == 1
    assert report["items"][0]["bar_count"] == 0
    assert report["items"][0]["enough_bars"] is False
    assert report["items"][0]["bar_end"] is None


def test_snapshot_membership_excludes_unrevisioned_live_observations(market_session):
    publish_market_snapshot(
        market_session,
        snapshot_id="snap",
        revision_id="old",
        feature_build_id="build-old",
        as_of=day(3),
    )
    market_session.commit()
    selected = resolve_market_scope(
        market_session, providers=["test-source"], snapshot_id="snap", as_of=day(6)
    )
    assert selected.as_of == day(3)
    assert selected.revision_ids == ("old",)
    assert selected.feature_build_ids == ("build-old",)
    item = market_coverage(market_session, selected)["items"][0]
    assert item["bar_count"] == 2
    assert item["raw_revision_bar_count"] == 2
    assert item["quote_count"] == 0
    # This snapshot's latest bar is day 2; its only feature row is day 1.
    # Published/compatible does not make that old feature a day-2 indicator.
    assert item["feature_metrics"]["market_features.sma20"] is False
    assert item["feature_matches_latest_bar"] is False
    assert item["latest_feature_at"] == day(1).isoformat()
    with pytest.raises(ValueError, match="earlier"):
        resolve_market_scope(
            market_session, providers=["test-source"], snapshot_id="snap", as_of=day(2)
        )


def test_universe_effective_time_and_feature_publication_are_required(market_session):
    with pytest.raises(LookupError, match="universe"):
        resolve_market_scope(
            market_session, providers=["test-source"], as_of=datetime(2026, 11, 1, tzinfo=UTC)
        )
    unpublished = market_session.get(MarketFeatureBuildRecord, "build-new")
    unpublished.published_at = day(8)
    market_session.commit()
    assert scope(market_session).feature_build_ids == ("build-old",)


def test_feature_build_must_match_the_adjustment_basis(market_session):
    for identifier in (3, 7):
        market_session.get(PriceBarRecord, identifier).adjustment_type = "adjusted"
    market_session.commit()
    assert scope(market_session).feature_build_ids == ("build-old",)
    adjusted = scope(market_session, adjustment_type="adjusted")
    assert adjusted.feature_build_ids == ("build-new",)
    item = market_coverage(market_session, adjusted)["items"][0]
    assert item["bar_count"] == 1
    assert item["adjustment_type"] == "adjusted"


def test_scope_manifest_is_json_safe_and_coverage_boundaries_are_validated(market_session):
    selected = scope(market_session)
    assert selected.manifest()["as_of"] == day(6).isoformat()
    with pytest.raises(ValueError, match="timezone-aware"):
        market_coverage(market_session, selected, start=datetime(2026, 11, 1))
    with pytest.raises(ValueError, match="after"):
        market_coverage(market_session, selected, start=day(5), end=day(4))
    with pytest.raises(ValueError, match="positive"):
        market_coverage(market_session, selected, required_bars=0)
    with pytest.raises(ValueError, match="aware"):
        MarketDataScope(
            as_of=datetime(2026, 11, 1),
            providers=("test",),
            revision_ids=(),
            feature_build_ids=(),
            universe_id="universe",
        )
