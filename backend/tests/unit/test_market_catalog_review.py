"""Independent controls for feature availability under revised source bars."""
from decimal import Decimal

from app.contexts.market.application.data_catalog import market_coverage, resolve_market_scope
from app.db.models import MarketFeatureBuildRecord, MarketFeatureRecord
from test_market_data_catalog import day, scope
from test_market_data_catalog import market_session as market_session


def test_published_feature_for_superseded_bar_is_not_available(market_session):
    # Make the latest feature a perfectly non-null value computed from old
    # inputs. The effective day-2 bar belongs to the new revision, so this value
    # cannot be offered for that corrected day even though both are published.
    build = market_session.get(MarketFeatureBuildRecord, "build-new")
    build.input_revision_set_hash = "content-old"
    build.config_hash = "independent-old-input-build"
    market_session.get(MarketFeatureRecord, 2).sma20 = Decimal("999")
    market_session.commit()
    item = market_coverage(market_session, scope(market_session))["items"][0]
    assert item["raw_feature_row_count"] == 2
    assert item["compatible_feature_row_count"] == 1
    assert item["latest_feature_at"] == day(1).isoformat()
    assert item["feature_metrics"]["market_features.sma20"] is False
    assert item["feature_matches_latest_bar"] is False


def test_valid_latest_feature_preserves_its_timestamp_and_receipt(market_session):
    market_session.get(MarketFeatureRecord, 2).sma20 = Decimal("120")
    market_session.commit()
    item = market_coverage(market_session, scope(market_session))["items"][0]
    assert item["feature_metrics"]["market_features.sma20"] is True
    assert item["latest_feature_at"] == day(2).isoformat()
    assert item["latest_feature_received_at"] == day(5).isoformat()
    assert item["feature_matches_latest_bar"] is True
    assert item["feature_build_id"] == "build-new"


def test_old_compatible_feature_does_not_prove_latest_bar_indicator(market_session):
    market_session.get(MarketFeatureRecord, 2).sma20 = Decimal("120")
    market_session.commit()
    later_scope = resolve_market_scope(
        market_session, providers=["test-source"], as_of=day(8)
    )
    current = market_coverage(market_session, later_scope)["items"][0]
    assert current["bar_end"] == day(7).isoformat()
    assert current["latest_feature_at"] == day(2).isoformat()
    assert current["feature_metrics"]["market_features.sma20"] is False
    assert current["feature_matches_latest_bar"] is False
    # Requesting the historical day explicitly makes the same valid feature
    # relevant again. Availability must be assessed inside the requested range.
    historical = market_coverage(
        market_session, later_scope, start=day(2), end=day(2)
    )["items"][0]
    assert historical["feature_metrics"]["market_features.sma20"] is True
    assert historical["feature_matches_latest_bar"] is True


def test_feature_receipt_after_as_of_remains_unavailable(market_session):
    feature = market_session.get(MarketFeatureRecord, 2)
    feature.sma20 = Decimal("120")
    feature.available_at = day(8)
    market_session.commit()
    item = market_coverage(market_session, scope(market_session))["items"][0]
    assert item["latest_feature_at"] == day(1).isoformat()
    assert item["feature_metrics"]["market_features.sma20"] is False
    assert item["feature_matches_latest_bar"] is False
