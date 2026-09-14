from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from app.db.models import (
    HoldingSnapshotRecord,
    InstrumentRecord,
    PortfolioRecord,
    PortfolioSnapshotRecord,
)
from sqlalchemy import select
from sqlalchemy.orm import Session


class SqlAlchemyPortfolioReader:
    """Read the latest immutable portfolio snapshot for one application user."""

    provider_name = "ssi-database"

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    @staticmethod
    def _utc(value: datetime) -> datetime:
        """Normalize SQLite's timezone-naive values at the repository boundary."""

        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    def overview(
        self,
        user_id: str,
        *,
        portfolio_name: str = "SSI Trading",
        as_of: datetime | None = None,
    ) -> dict[str, object]:
        cutoff = self._utc(as_of) if as_of else datetime.now(UTC)
        with self._session_factory() as session:
            portfolio = session.scalar(
                select(PortfolioRecord).where(
                    PortfolioRecord.user_id == user_id,
                    PortfolioRecord.name == portfolio_name,
                )
            )
            if portfolio is None:
                raise LookupError("portfolio is not available for this user")
            snapshot = session.scalar(
                select(PortfolioSnapshotRecord)
                .where(
                    PortfolioSnapshotRecord.portfolio_id == portfolio.id,
                    PortfolioSnapshotRecord.as_of <= cutoff,
                )
                .order_by(PortfolioSnapshotRecord.as_of.desc())
            )
            if snapshot is None:
                raise LookupError("portfolio has no published snapshot")
            rows = session.execute(
                select(HoldingSnapshotRecord, InstrumentRecord.ticker)
                .join(
                    InstrumentRecord,
                    InstrumentRecord.id == HoldingSnapshotRecord.instrument_id,
                )
                .where(HoldingSnapshotRecord.snapshot_id == snapshot.id)
                .order_by(HoldingSnapshotRecord.market_value.desc())
            ).all()
            holdings = [
                {
                    "ticker": ticker,
                    "quantity": holding.quantity,
                    "average_cost": holding.average_cost,
                    "market_price": holding.market_price,
                    "market_value": holding.market_value,
                    "unrealized_pnl": holding.unrealized_pnl,
                    "weight": holding.weight,
                }
                for holding, ticker in rows
            ]
            return {
                "provider": self.provider_name,
                "account": portfolio.provider_account_no or portfolio.name,
                "snapshot": {
                    "as_of": self._utc(snapshot.as_of),
                    "cash": snapshot.cash,
                    "market_value": snapshot.market_value,
                    "total_value": snapshot.total_value,
                    "realized_pnl": snapshot.realized_pnl,
                    "unrealized_pnl": snapshot.unrealized_pnl,
                    "hhi": snapshot.hhi,
                    "holdings": holdings,
                },
                "warnings": ["database_snapshot", "read_only", "no_trading_action_called"],
            }
