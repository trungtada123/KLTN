from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.contexts.portfolio.infrastructure.sqlalchemy_reader import SqlAlchemyPortfolioReader
from app.db.models import (
    Base,
    HoldingSnapshotRecord,
    InstrumentRecord,
    PortfolioRecord,
    PortfolioSnapshotRecord,
    UserRecord,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from tests.unit.test_market_seed import _seed_module


def test_portfolio_reader_returns_latest_snapshot_without_recalculation() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    with Session(engine) as session:
        _seed_module().seed_database(session)
        instrument = session.query(InstrumentRecord).filter_by(ticker="FPT").one()
        session.add(UserRecord(id="user-1", display_name="User 1", created_at=as_of))
        portfolio = PortfolioRecord(
            id="portfolio-1",
            user_id="user-1",
            name="SSI Trading",
            provider_account_no="ACC-1",
            created_at=as_of,
        )
        session.add(portfolio)
        snapshot = PortfolioSnapshotRecord(
            id="snapshot-1",
            portfolio_id=portfolio.id,
            as_of=as_of,
            cash=Decimal("1000"),
            market_value=Decimal("2000"),
            total_value=Decimal("3000"),
            realized_pnl=Decimal("10"),
            unrealized_pnl=Decimal("20"),
            hhi=Decimal("0.5"),
            calculation_version="v1",
            ledger_through_sequence=3,
            ledger_hash="a" * 64,
        )
        session.add(snapshot)
        session.add(
            HoldingSnapshotRecord(
                snapshot_id=snapshot.id,
                instrument_id=instrument.id,
                quantity=Decimal("2"),
                average_cost=Decimal("900"),
                market_price=Decimal("1000"),
                market_value=Decimal("2000"),
                unrealized_pnl=Decimal("200"),
                weight=Decimal("0.6666666667"),
            )
        )
        session.commit()

    result = SqlAlchemyPortfolioReader(factory).overview("user-1", as_of=as_of)
    assert result["provider"] == "ssi-database"
    assert result["account"] == "ACC-1"
    assert result["snapshot"]["total_value"] == Decimal("3000.0000")
    assert result["snapshot"]["holdings"][0]["ticker"] == "FPT"
    assert result["snapshot"]["as_of"] == as_of


def test_portfolio_reader_keeps_users_and_point_in_time_snapshots_isolated() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    early = datetime(2026, 9, 9, 8, tzinfo=UTC)
    late = datetime(2026, 9, 10, 8, tzinfo=UTC)
    with Session(engine) as session:
        session.add_all(
            [
                UserRecord(id="user-a", display_name="User A", created_at=early),
                UserRecord(id="user-b", display_name="User B", created_at=early),
                PortfolioRecord(
                    id="portfolio-a",
                    user_id="user-a",
                    name="SSI Trading:ACC-A",
                    provider_account_no="ACC-A",
                    created_at=early,
                ),
                PortfolioRecord(
                    id="portfolio-b",
                    user_id="user-b",
                    name="SSI Trading:ACC-B",
                    provider_account_no="ACC-B",
                    created_at=early,
                ),
            ]
        )
        session.add_all(
            [
                PortfolioSnapshotRecord(
                    id="a-early",
                    portfolio_id="portfolio-a",
                    as_of=early,
                    cash=Decimal("100"),
                    market_value=Decimal("0"),
                    total_value=Decimal("100"),
                    realized_pnl=Decimal("0"),
                    unrealized_pnl=Decimal("0"),
                    hhi=Decimal("0"),
                    calculation_version="v1",
                    ledger_through_sequence=0,
                    ledger_hash="a" * 64,
                ),
                PortfolioSnapshotRecord(
                    id="a-late",
                    portfolio_id="portfolio-a",
                    as_of=late,
                    cash=Decimal("200"),
                    market_value=Decimal("0"),
                    total_value=Decimal("200"),
                    realized_pnl=Decimal("0"),
                    unrealized_pnl=Decimal("0"),
                    hhi=Decimal("0"),
                    calculation_version="v1",
                    ledger_through_sequence=0,
                    ledger_hash="b" * 64,
                ),
                PortfolioSnapshotRecord(
                    id="b-early",
                    portfolio_id="portfolio-b",
                    as_of=early,
                    cash=Decimal("999"),
                    market_value=Decimal("0"),
                    total_value=Decimal("999"),
                    realized_pnl=Decimal("0"),
                    unrealized_pnl=Decimal("0"),
                    hhi=Decimal("0"),
                    calculation_version="v1",
                    ledger_through_sequence=0,
                    ledger_hash="c" * 64,
                ),
            ]
        )
        session.commit()

    reader = SqlAlchemyPortfolioReader(factory)
    result = reader.overview("user-a", as_of=early)

    assert result["account"] == "ACC-A"
    assert result["snapshot"]["total_value"] == Decimal("100.0000")
    assert result["snapshot"]["as_of"] == early


def test_portfolio_reader_reports_missing_snapshot_for_existing_user_portfolio() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    with Session(engine) as session:
        session.add(UserRecord(id="user-empty", display_name="Empty", created_at=as_of))
        session.add(
            PortfolioRecord(
                id="portfolio-empty",
                user_id="user-empty",
                name="SSI Trading",
                created_at=as_of,
            )
        )
        session.commit()

    with pytest.raises(LookupError, match="no published snapshot"):
        SqlAlchemyPortfolioReader(factory).overview("user-empty", as_of=as_of)


def test_reader_prefers_full_precision_immutable_provider_metadata() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    source_row = {
        "ticker": "FPT",
        "quantity": "2.123456789",
        "average_cost": "900.123456789",
        "market_price": "1000.123456789",
        "market_value": "2123.719040",
        "unrealized_pnl": "212.719040",
        "weight": "1",
        "provider_market_value": "2200.009876543",
        "price_source": "ssi-securities-summary",
        "price_trading_date": "2026-09-08",
        "price_observed_at": "2026-09-09T08:00:00+00:00",
        "block_quantity": "3.111111111",
        "t1_sell_quantity": "1.222222222",
        "field_provenance": {"quantity": "position.quantity"},
    }
    source_metadata = {
        "valuation_schema_version": "ssi-portfolio-v2",
        "cash": "1000.000000001",
        "total_debt": "12.000000009",
        "market_value": "2123.719040",
        "priced_market_value": "2123.719040",
        "reported_market_value": "2200.000000003",
        "total_value": "3123.719040",
        "calculated_net_value": "3111.719040",
        "total_assets": "3223.719040",
        "total_equity": "3123.719040",
        "investment_asset": None,
        "unrealized_pnl": "212.719040",
        "realized_pnl": None,
        "hhi": "1",
        "weight_basis": "priced_equity_positions",
        "valuation_complete": True,
        "pnl_complete": True,
        "reconciliation": {"calculated_minus_reported_market_value": "-76.280960003"},
        "warnings": ["source_conflict:cash:accountBalance_vs_ppmmrAccount"],
        "as_of": as_of.isoformat(),
        "holdings": [source_row],
    }
    with Session(engine) as session:
        _seed_module().seed_database(session)
        instrument = session.query(InstrumentRecord).filter_by(ticker="FPT").one()
        session.add(UserRecord(id="user-exact", display_name="Exact", created_at=as_of))
        portfolio = PortfolioRecord(
            id="portfolio-exact",
            user_id="user-exact",
            name="SSI Trading:ACC-EXACT",
            provider_account_no="ACC-EXACT",
            created_at=as_of,
        )
        session.add(portfolio)
        snapshot = PortfolioSnapshotRecord(
            id="snapshot-exact",
            portfolio_id=portfolio.id,
            as_of=as_of,
            cash=Decimal("1000"),
            market_value=Decimal("2123.719040"),
            total_value=Decimal("3123.719040"),
            realized_pnl=None,
            unrealized_pnl=Decimal("212.719040"),
            hhi=Decimal("1"),
            calculation_version="provider-v2:exact",
            source_metadata=source_metadata,
            ledger_through_sequence=0,
            ledger_hash="d" * 64,
        )
        session.add(snapshot)
        session.add(
            HoldingSnapshotRecord(
                snapshot_id=snapshot.id,
                instrument_id=instrument.id,
                quantity=Decimal("2.123456"),
                average_cost=Decimal("900.123456"),
                market_price=Decimal("1000.123456"),
                market_value=Decimal("2123.719040"),
                unrealized_pnl=Decimal("212.719040"),
                weight=Decimal("1"),
            )
        )
        session.commit()

    result = SqlAlchemyPortfolioReader(factory).overview(
        "user-exact", portfolio_name=None, account_no="ACC-EXACT", as_of=as_of
    )
    snapshot_view = result["snapshot"]
    assert snapshot_view["cash"] == "1000.000000001"
    assert snapshot_view["reported_market_value"] == "2200.000000003"
    assert (
        snapshot_view["reconciliation"]["calculated_minus_reported_market_value"] == "-76.280960003"
    )
    assert snapshot_view["realized_pnl"] is None
    assert snapshot_view["weight_basis"] == "priced_equity_positions"
    assert snapshot_view["holdings"][0]["quantity"] == "2.123456789"
    assert snapshot_view["holdings"][0]["block_quantity"] == "3.111111111"
    assert snapshot_view["holdings"][0]["t1_sell_quantity"] == "1.222222222"
    assert "source_conflict:cash:accountBalance_vs_ppmmrAccount" in result["warnings"]


def test_default_reader_rejects_multiple_prefixed_accounts_as_ambiguous() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
    with Session(engine) as session:
        session.add(UserRecord(id="user-multiple", display_name="Multiple", created_at=as_of))
        session.add_all(
            [
                PortfolioRecord(
                    id="portfolio-cash",
                    user_id="user-multiple",
                    name="SSI Trading:CASH-ACCOUNT",
                    provider_account_no="CASH-ACCOUNT",
                    created_at=as_of,
                ),
                PortfolioRecord(
                    id="portfolio-margin",
                    user_id="user-multiple",
                    name="SSI Trading:MARGIN-ACCOUNT",
                    provider_account_no="MARGIN-ACCOUNT",
                    created_at=as_of,
                ),
            ]
        )
        session.add_all(
            [
                PortfolioSnapshotRecord(
                    id="cash-snapshot",
                    portfolio_id="portfolio-cash",
                    as_of=as_of,
                    cash=Decimal("100"),
                    market_value=Decimal("0"),
                    total_value=Decimal("100"),
                    realized_pnl=None,
                    unrealized_pnl=Decimal("0"),
                    hhi=Decimal("0"),
                    calculation_version="provider-v2:cash",
                    ledger_through_sequence=0,
                    ledger_hash="e" * 64,
                ),
                PortfolioSnapshotRecord(
                    id="margin-snapshot",
                    portfolio_id="portfolio-margin",
                    as_of=as_of,
                    cash=Decimal("200"),
                    market_value=Decimal("0"),
                    total_value=Decimal("200"),
                    realized_pnl=None,
                    unrealized_pnl=Decimal("0"),
                    hhi=Decimal("0"),
                    calculation_version="provider-v2:margin",
                    ledger_through_sequence=0,
                    ledger_hash="f" * 64,
                ),
            ]
        )
        session.commit()

    with pytest.raises(LookupError, match="ambiguous"):
        SqlAlchemyPortfolioReader(factory).overview("user-multiple", as_of=as_of)
