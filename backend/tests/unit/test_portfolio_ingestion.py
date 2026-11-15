from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
from app.contexts.portfolio.application.ingestion import persist_provider_snapshot
from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.domain.provider_models import (
    ProviderPortfolio,
    ProviderPosition,
    normalize_trading_portfolio,
)
from app.contexts.portfolio.infrastructure.sqlalchemy_reader import SqlAlchemyPortfolioReader
from app.db.models import Base, PortfolioRecord, PortfolioSnapshotRecord
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from tests.unit.test_market_seed import _seed_module


def test_provider_portfolio_snapshot_is_idempotent_and_separate_from_ledger() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    provider = ProviderPortfolio(
        account="ACC-1",
        cash=Decimal("100000"),
        positions=(
            ProviderPosition(
                ticker="FPT",
                quantity=Decimal("2"),
                average_cost=Decimal("70000"),
            ),
        ),
        source="fixture-trading",
        total_debt=Decimal("0"),
    )
    with Session(engine) as session:
        _seed_module().seed_database(session)
        session.commit()
        first = persist_provider_snapshot(
            session,
            user_id="user-1",
            portfolio=provider,
            market=FixtureMarketDataProvider(),
            as_of=as_of,
        )
        second = persist_provider_snapshot(
            session,
            user_id="user-1",
            portfolio=provider,
            market=FixtureMarketDataProvider(),
            as_of=as_of,
        )
        assert first.inserted is True
        assert second.inserted is False
        assert first.snapshot_id == second.snapshot_id
        assert session.scalar(select(func.count()).select_from(PortfolioSnapshotRecord)) == 1
        snapshot = session.get(PortfolioSnapshotRecord, first.snapshot_id)
        assert snapshot is not None
        stored_portfolio = session.get(PortfolioRecord, first.portfolio_id)
        assert stored_portfolio is not None
        assert stored_portfolio.provider_account_no == "ACC-1"
        assert snapshot.calculation_version.startswith("provider-v2:")
        assert snapshot.ledger_through_sequence == 0
        assert snapshot.realized_pnl is None
        assert snapshot.source_metadata["cash"] == "100000"
        assert snapshot.source_metadata["weight_basis"] == "priced_equity_positions"

        other_account = ProviderPortfolio(
            account="ACC-2",
            cash=provider.cash,
            positions=provider.positions,
            source=provider.source,
            total_debt=Decimal("0"),
        )
        with pytest.raises(ValueError, match="does not match"):
            persist_provider_snapshot(
                session,
                user_id="user-1",
                portfolio=other_account,
                market=FixtureMarketDataProvider(),
                as_of=as_of,
            )


def test_ssi_import_requires_the_same_validated_live_valuation() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    provider = ProviderPortfolio(
        account="ACC-1",
        cash=Decimal("0"),
        positions=(),
        source="ssi-trading",
        total_debt=Decimal("0"),
        total_equity=Decimal("0"),
        reported_market_value=Decimal("0"),
    )
    with Session(engine) as session, pytest.raises(ValueError, match="validated live valuation"):
        persist_provider_snapshot(
            session,
            user_id="user-ssi",
            portfolio=provider,
            market=FixtureMarketDataProvider(),
            as_of=as_of,
        )


def test_empty_ssi_account_round_trips_zero_values_and_null_stock_hhi() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    provider = ProviderPortfolio(
        account="ACC-EMPTY",
        cash=Decimal("0"),
        positions=(),
        source="ssi-trading",
        total_debt=Decimal("0"),
        total_equity=Decimal("0"),
        reported_market_value=Decimal("0"),
    )
    valuation = enrich_provider_portfolio(provider, None, allow_market_fallback=False)
    valuation["as_of"] = as_of
    with Session(engine) as session:
        _seed_module().seed_database(session)
        result = persist_provider_snapshot(
            session,
            user_id="user-empty-ssi",
            portfolio=provider,
            market=None,
            as_of=as_of,
            portfolio_name="SSI Trading:ACC-EMPTY",
            valuation=valuation,
        )
        assert result.inserted is True
        assert result.holdings_seen == 0
        snapshot = session.get(PortfolioSnapshotRecord, result.snapshot_id)
        assert snapshot is not None
        assert snapshot.cash == Decimal("0")
        assert snapshot.market_value == Decimal("0")
        assert snapshot.total_value == Decimal("0")
        assert snapshot.realized_pnl is None
        assert snapshot.hhi is None

    readback = SqlAlchemyPortfolioReader(factory).overview(
        "user-empty-ssi", portfolio_name=None, account_no="ACC-EMPTY", as_of=as_of
    )
    assert readback["snapshot"]["cash"] == "0"
    assert readback["snapshot"]["market_value"] == "0"
    assert readback["snapshot"]["total_value"] == "0"
    assert readback["snapshot"]["hhi"] is None
    assert readback["snapshot"]["realized_pnl"] is None
    assert readback["snapshot"]["holdings"] == []
    assert "allocation_undefined_no_equity_positions" in readback["warnings"]


def test_negative_ssi_cash_round_trips_and_keeps_literal_total_equity() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    provider = normalize_trading_portfolio(
        {
            "equity": {
                "accountNo": "ACC-NEGATIVE",
                "accountBalance": "-500",
                "totalDebt": "0",
                "totalEquity": "9000",
            }
        },
        {"data": {"equity": []}},
        source="ssi-trading",
        ppmmr_payload={
            "equity": {
                "accountNo": "ACC-NEGATIVE",
                "totalDebt": "0",
                "totalEquity": "9500",
                "lmv": "1000",
            }
        },
    )
    valuation = enrich_provider_portfolio(provider, None, allow_market_fallback=False)
    valuation["as_of"] = as_of
    assert valuation["cash"] == Decimal("-500")
    assert valuation["calculated_net_value"] == Decimal("-500")
    assert valuation["total_value"] == Decimal("9000")
    assert valuation["total_value_source"] == "ssi-account-balance-total-equity"

    with Session(engine) as session:
        result = persist_provider_snapshot(
            session,
            user_id="user-negative-cash",
            portfolio=provider,
            market=None,
            as_of=as_of,
            portfolio_name="SSI Trading:ACC-NEGATIVE",
            valuation=valuation,
        )
        assert result.inserted is True
        snapshot = session.get(PortfolioSnapshotRecord, result.snapshot_id)
        assert snapshot is not None
        assert snapshot.cash == Decimal("-500")
        assert snapshot.total_value == Decimal("9000")
        assert snapshot.realized_pnl is None

    readback = SqlAlchemyPortfolioReader(factory).overview(
        "user-negative-cash", portfolio_name=None, account_no="ACC-NEGATIVE", as_of=as_of
    )
    assert readback["snapshot"]["cash"] == "-500"
    assert readback["snapshot"]["total_value"] == "9000"
    assert readback["snapshot"]["calculated_net_value"] == "-500"
    assert readback["snapshot"]["total_equity"] == "9000"
    assert readback["snapshot"]["reported_market_value"] == "1000"
    assert readback["snapshot"]["valuation_units_status"] == "unverified"
    assert readback["snapshot"]["valuation_kind"] == "application_estimate"
    assert readback["snapshot"]["valuation_assumptions"] == valuation["valuation_assumptions"]
    assert "source_conflict:total_equity:accountBalance_vs_ppmmrAccount" in readback["warnings"]


@pytest.mark.parametrize(
    ("field", "bad_value", "message"),
    [
        ("market_value", Decimal("250"), "quantity times quote"),
        ("unrealized_pnl", Decimal("999"), "PnL does not match"),
        ("price_source", "market_provider", "verified SSI quote source"),
    ],
)
def test_ssi_import_rejects_forged_or_rescaled_holding_calculations(
    field: str, bad_value: Decimal, message: str
) -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    provider = ProviderPortfolio(
        account="ACC-1",
        cash=Decimal("1000"),
        positions=(
            ProviderPosition(ticker="FPT", quantity=Decimal("2"), average_cost=Decimal("90")),
        ),
        source="ssi-trading",
        total_debt=Decimal("0"),
        total_equity=Decimal("1200"),
        reported_market_value=Decimal("200"),
    )
    valuation = enrich_provider_portfolio(
        provider,
        None,
        price_overrides={"FPT": Decimal("100")},
        allow_market_fallback=False,
    )
    valuation["as_of"] = as_of
    valuation["holdings"][0].update(
        {
            "price_source": "ssi-securities-summary",
            "price_as_of": None,
            "price_trading_date": as_of.date().isoformat(),
            "price_observed_at": as_of,
        }
    )
    valuation["holdings"][0][field] = bad_value
    with Session(engine) as session, pytest.raises(ValueError, match=message):
        persist_provider_snapshot(
            session,
            user_id="user-ssi",
            portfolio=provider,
            market=None,
            as_of=as_of,
            valuation=valuation,
        )


@pytest.mark.parametrize(
    ("as_of", "quote_day", "quote_source", "trade_time", "message"),
    [
        (
            datetime(2026, 9, 9, 18, tzinfo=UTC),
            "2026-09-11",
            "ssi-securities-summary",
            None,
            "trading date is outside the observed window",
        ),
        (
            datetime(2026, 9, 9, 8, tzinfo=UTC),
            "1990-01-01",
            "ssi-securities-summary",
            None,
            "trading date is outside the observed window",
        ),
        (
            datetime(2026, 9, 9, 8, tzinfo=UTC),
            "2026-09-08",
            "ssi-v3-trade",
            datetime(2026, 9, 8, 17, 30, tzinfo=UTC),
            "does not match its local trade date",
        ),
    ],
)
def test_ssi_import_rejects_future_or_stale_quote_trading_dates(
    as_of: datetime,
    quote_day: str,
    quote_source: str,
    trade_time: datetime | None,
    message: str,
) -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    provider = ProviderPortfolio(
        account="ACC-1",
        cash=Decimal("1000"),
        positions=(
            ProviderPosition(ticker="FPT", quantity=Decimal("2"), average_cost=Decimal("90")),
        ),
        source="ssi-trading",
        total_debt=Decimal("0"),
        total_equity=Decimal("1200"),
        reported_market_value=Decimal("200"),
    )
    valuation = enrich_provider_portfolio(
        provider,
        None,
        price_overrides={"FPT": Decimal("100")},
        allow_market_fallback=False,
    )
    valuation["as_of"] = as_of
    valuation["holdings"][0].update(
        {
            "price_source": quote_source,
            "price_as_of": trade_time,
            "price_trading_date": quote_day,
            "price_observed_at": as_of,
        }
    )
    with Session(engine) as session, pytest.raises(ValueError, match=message):
        persist_provider_snapshot(
            session,
            user_id="user-ssi",
            portfolio=provider,
            market=None,
            as_of=as_of,
            valuation=valuation,
        )
