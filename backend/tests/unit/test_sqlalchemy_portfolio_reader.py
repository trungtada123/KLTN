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
                    name="SSI Trading",
                    provider_account_no="ACC-A",
                    created_at=early,
                ),
                PortfolioRecord(
                    id="portfolio-b",
                    user_id="user-b",
                    name="SSI Trading",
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
