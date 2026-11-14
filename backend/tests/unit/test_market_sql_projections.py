"""Independent fixture checks; SQLite semantics do not certify real PostgreSQL."""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

import pytest
from app.contexts.market.application.data_catalog import PUBLIC_MODELS
from app.contexts.market.infrastructure.sql_projections import (
    _projection_selects,
    build_market_lineage_sql,
    build_market_projection_selects,
    build_market_projection_sql,
)
from app.db.models import (
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketFundamentalRecord,
    PriceBarRecord,
    QuoteEventRecord,
)
from test_market_data_catalog import day, scope
from test_market_data_catalog import market_session as market_session


def rows(session, name, selected=None, **kwargs):
    statements = build_market_projection_selects(selected or scope(session), **kwargs)
    return session.execute(statements[name]).mappings().all()


def bar(identifier, *, revision="new", timestamp=None, instrument="instrument-a", close=100):
    return PriceBarRecord(
        id=identifier,
        revision_id=revision,
        instrument_id=instrument,
        timeframe="1D",
        ts=timestamp or day(1),
        open=close,
        high=close,
        low=close,
        close=close,
        volume=100,
        value=None,
        timezone="Asia/Ho_Chi_Minh",
        adjustment_type="unadjusted",
        available_at=day(5),
    )


def complete_new_history(session):
    session.add(bar(20))
    session.commit()


def test_six_relations_preserve_exact_public_columns(market_session):
    statements = build_market_projection_selects(scope(market_session))
    assert set(statements) == set(PUBLIC_MODELS)
    for name, statement in statements.items():
        expected = list(PUBLIC_MODELS[name].__table__.c.keys())
        assert list(statement.selected_columns.keys()) == expected


def test_effective_bars_exclude_duplicate_and_ineligible_rows(market_session):
    # A forged wider ID list cannot evade the SQL-side publication/provider/cutoff checks.
    selected = replace(
        scope(market_session), revision_ids=("old", "new", "late", "staged", "foreign")
    )
    actual = rows(market_session, "price_bars", selected)
    assert {(r["revision_id"], r["close"]) for r in actual} == {
        ("old", Decimal("100")),
        ("new", Decimal("120")),
    }
    assert len(actual) == 2
    revisions = rows(market_session, "market_data_revisions", selected)
    assert {r["id"] for r in revisions} == {"old", "new"}


def test_every_relation_uses_pinned_universe_and_optional_tickers(market_session):
    market_session.add(bar(21, instrument="instrument-b"))
    market_session.commit()
    assert [r["id"] for r in rows(market_session, "instruments")] == ["instrument-a"]
    assert len(rows(market_session, "price_bars", tickers=[" aaa "])) == 2
    assert rows(market_session, "price_bars", tickers=["BBB"]) == []
    assert rows(market_session, "instruments", tickers=["BBB"]) == []
    for name in ("quote_events", "market_fundamentals", "market_features"):
        assert rows(market_session, name, tickers=["BBB"]) == []


def test_available_at_and_adjustment_are_not_delegated_to_model(market_session):
    corrected = market_session.get(PriceBarRecord, 3)
    corrected.available_at = day(8)
    market_session.commit()
    assert {r["close"] for r in rows(market_session, "price_bars")} == {
        Decimal("100"), Decimal("110")
    }
    corrected.available_at = day(5)
    corrected.adjustment_type = "adjusted"
    market_session.commit()
    assert {r["close"] for r in rows(market_session, "price_bars")} == {
        Decimal("100"), Decimal("110")
    }
    adjusted = replace(scope(market_session), adjustment_type="adjusted")
    assert [r["close"] for r in rows(market_session, "price_bars", adjusted)] == [Decimal("120")]


def test_interval_is_inclusive_and_does_not_broaden_empty_request(market_session):
    assert [r["close"] for r in rows(market_session, "price_bars", start=day(2), end=day(2))] == [
        Decimal("120")
    ]
    assert rows(market_session, "price_bars", start=day(4), end=day(6)) == []
    assert rows(market_session, "price_bars", start=day(9), end=day(10)) == []


def test_quote_deduplication_and_snapshot_null_revision_exclusion(market_session):
    market_session.add(
        QuoteEventRecord(
            id=20,
            event_id="corrected-observation",
            provider="test-source",
            revision_id="old",
            instrument_id="instrument-a",
            event_time=day(2),
            price=125,
            volume=2000,
            channel="daily_summary_snapshot",
            available_at=day(5),
        )
    )
    market_session.commit()
    actual = rows(market_session, "quote_events")
    assert [(r["id"], r["volume"]) for r in actual] == [(20, 2000)]
    snapshot = replace(scope(market_session), snapshot_id="pinned", revision_ids=("old",))
    assert [r["id"] for r in rows(market_session, "quote_events", snapshot)] == [20]
    snapshot_without_revision = replace(snapshot, revision_ids=())
    assert rows(market_session, "quote_events", snapshot_without_revision) == []
    assert rows(market_session, "price_bars", snapshot_without_revision) == []


@pytest.mark.parametrize("provider,channel", [
    ("ssi-fcdata-v3", "ssi_v3_trade"),
    ("ssi-fcdata-v2", "signalr_x_trade"),
])
def test_matched_quote_scope_filters_before_deduplication(market_session, provider, channel):
    def quote(identifier, channel, available_at):
        return QuoteEventRecord(
            id=identifier, event_id=f"quote-{identifier}", provider=provider,
            revision_id=None, instrument_id="instrument-a", event_time=day(2),
            price=120, volume=2000, channel=channel, available_at=available_at,
        )

    market_session.add_all([
        quote(21, channel, day(3)),
        quote(22, "daily_summary_snapshot", day(4)),
        quote(23, channel, day(3)),
    ])
    market_session.commit()
    selected = replace(scope(market_session), providers=(provider,))
    assert [r["id"] for r in rows(market_session, "quote_events", selected)] == [22]
    assert {
        r["id"] for r in rows(market_session, "quote_events", selected, matched_trades_only=True)
    } == {21, 23}


def test_fundamental_same_timestamp_deduplicates_without_null_fallback(market_session):
    market_session.add(
        MarketFundamentalRecord(
            id="new-fact",
            provider="test-source",
            revision_id="new",
            instrument_id="instrument-a",
            as_of=day(1),
            revision_hash="new-fact-hash",
            pe=None,
            available_at=day(5),
        )
    )
    market_session.commit()
    actual = rows(market_session, "market_fundamentals")
    assert [(r["id"], r["pe"]) for r in actual] == [("new-fact", None)]


def test_features_require_consistent_full_input_history(market_session):
    # day2 uses new bars but day1 remains old: a build naming only new inputs
    # cannot prove a complete indicator window.
    assert [r["id"] for r in rows(market_session, "market_features")] == [1]
    assert rows(market_session, "market_features", start=day(2), end=day(2)) == []
    complete_new_history(market_session)
    assert [r["id"] for r in rows(market_session, "market_features")] == [2]


def test_partial_earlier_correction_invalidates_old_later_feature(market_session):
    market_session.get(PriceBarRecord, 3).ts = day(1)
    market_session.add(
        MarketFeatureRecord(
            id=20,
            feature_build_id="build-old",
            instrument_id="instrument-a",
            timeframe="1D",
            ts=day(2),
            sma20=999,
            available_at=day(3),
        )
    )
    market_session.commit()
    # The feature timestamp still has an old bar; matching only that timestamp
    # would expose999. Even a narrow day2 request must see the earlier repair.
    assert rows(market_session, "market_features", start=day(2), end=day(2)) == []


@pytest.mark.parametrize(
    "change", ["unpublished", "future_publication", "future_receipt", "unlisted"]
)
def test_feature_build_and_row_availability_rechecked(market_session, change):
    complete_new_history(market_session)
    selected = scope(market_session)
    if change == "unpublished":
        market_session.get(MarketFeatureBuildRecord, "build-new").status = "draft"
    elif change == "future_publication":
        market_session.get(MarketFeatureBuildRecord, "build-new").published_at = day(8)
    elif change == "future_receipt":
        market_session.get(MarketFeatureRecord, 2).available_at = day(8)
    else:
        selected = replace(selected, feature_build_ids=("build-old",))
    market_session.commit()
    assert rows(market_session, "market_features", selected) == []


def test_mixed_adjustment_input_revision_cannot_certify_feature_basis(market_session):
    complete_new_history(market_session)
    selected = scope(market_session)
    # Even an already-resolved scope cannot make a build's mixed input basis
    # unadjusted. A distinct timestamp avoids the physical bar unique key.
    mixed = bar(22, timestamp=day(3))
    mixed.adjustment_type = "adjusted"
    market_session.add(mixed)
    market_session.commit()
    assert rows(market_session, "market_features", selected) == []


def test_build_metadata_includes_only_actually_exposed_builds(market_session):
    _, lineage = _projection_selects(scope(market_session))
    assert [r["id"] for r in market_session.execute(lineage).mappings()] == ["build-old"]
    complete_new_history(market_session)
    _, lineage = _projection_selects(scope(market_session))
    actual = market_session.execute(lineage).mappings().all()
    assert [(r["id"], r["input_revision_set_hash"]) for r in actual] == [
        ("build-new", "content-new")
    ]


def test_postgresql_compile_qualifies_server_schema_without_mutating_orm(market_session):
    statements = build_market_projection_sql(scope(market_session), schema="isolated_acceptance")
    assert set(statements) == set(PUBLIC_MODELS)
    for statement in statements.values():
        assert "isolated_acceptance." in statement
        assert "public." not in statement
        assert "__[SCHEMA" not in statement
        assert "__[POSTCOMPILE" not in statement
    assert all(model.__table__.schema is None for model in PUBLIC_MODELS.values())
    metadata = build_market_lineage_sql(scope(market_session), schema="isolated_acceptance")
    assert set(metadata) == {"market_feature_builds"}
    assert "input_revision_set_hash" in metadata["market_feature_builds"]


def test_literals_and_schema_are_quoted_by_sqlalchemy(market_session):
    selected = replace(scope(market_session), universe_id="u' OR TRUE --")
    statements = build_market_projection_sql(
        selected, schema='odd"schema', tickers=["AAA' OR TRUE --"]
    )
    instrument_sql = statements["instruments"]
    assert '"odd""schema".instruments' in instrument_sql
    assert "'u'' OR TRUE --'" in instrument_sql
    assert "'AAA'' OR TRUE --'" in instrument_sql
    assert rows(market_session, "instruments", selected, tickers=["AAA' OR TRUE --"]) == []


@pytest.mark.parametrize("kwargs", [
    {"start": datetime(2026, 11, 1)},
    {"end": datetime(2026, 11, 1)},
    {"start": day(5), "end": day(4)},
    {"timeframe": "1m"},
    {"tickers": "AAA"},
])
def test_invalid_bounds_and_contract_values_rejected(market_session, kwargs):
    with pytest.raises(ValueError):
        build_market_projection_selects(scope(market_session), **kwargs)


def test_single_provider_and_explicit_schema_required(market_session):
    with pytest.raises(ValueError, match="exactly one"):
        build_market_projection_selects(replace(scope(market_session), providers=("a", "b")))
    with pytest.raises(ValueError, match="schema"):
        build_market_projection_sql(scope(market_session), schema="")
