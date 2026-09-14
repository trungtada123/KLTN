from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
from app.contexts.portfolio.application.ingestion import persist_provider_snapshot
from app.contexts.portfolio.domain.provider_models import ProviderPortfolio, ProviderPosition
from app.db.models import Base, PortfolioRecord, PortfolioSnapshotRecord
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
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
        assert snapshot.calculation_version.startswith("provider-v1:")
        assert snapshot.ledger_through_sequence == 0

        other_account = ProviderPortfolio(
            account="ACC-2",
            cash=provider.cash,
            positions=provider.positions,
            source=provider.source,
        )
        with pytest.raises(ValueError, match="does not match"):
            persist_provider_snapshot(
                session,
                user_id="user-1",
                portfolio=other_account,
                market=FixtureMarketDataProvider(),
                as_of=as_of,
            )
