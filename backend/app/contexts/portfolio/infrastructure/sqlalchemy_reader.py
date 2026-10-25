from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from app.db.models import (
    HoldingSnapshotRecord,
    InstrumentRecord,
    PortfolioRecord,
    PortfolioSnapshotRecord,
)
from sqlalchemy import func, or_, select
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
        portfolio_name: str | None = "SSI Trading",
        portfolio_id: str | None = None,
        account_no: str | None = None,
        as_of: datetime | None = None,
    ) -> dict[str, object]:
        cutoff = self._utc(as_of) if as_of else datetime.now(UTC)
        with self._session_factory() as session:
            if portfolio_id is not None:
                statement = select(PortfolioRecord).where(
                    PortfolioRecord.user_id == user_id,
                    PortfolioRecord.id == portfolio_id,
                )
                if account_no is not None:
                    statement = statement.where(PortfolioRecord.provider_account_no == account_no)
                portfolio = session.scalar(statement)
            elif account_no is not None:
                matches = session.scalars(
                    select(PortfolioRecord).where(
                        PortfolioRecord.user_id == user_id,
                        PortfolioRecord.provider_account_no == account_no,
                    )
                ).all()
                if len(matches) > 1:
                    raise LookupError("portfolio selector is ambiguous for this user")
                portfolio = matches[0] if matches else None
            elif portfolio_name == "SSI Trading":
                matches = session.scalars(
                    select(PortfolioRecord).where(
                        PortfolioRecord.user_id == user_id,
                        or_(
                            PortfolioRecord.name == "SSI Trading",
                            PortfolioRecord.name.startswith("SSI Trading:"),
                        ),
                    )
                ).all()
                if len(matches) > 1:
                    raise LookupError("portfolio selector is ambiguous for this user")
                portfolio = matches[0] if matches else None
            elif portfolio_name is not None:
                portfolio = session.scalar(
                    select(PortfolioRecord).where(
                        PortfolioRecord.user_id == user_id,
                        PortfolioRecord.name == portfolio_name,
                    )
                )
            else:
                raise ValueError("portfolio_id, account_no, or portfolio_name is required")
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
            versions_at_snapshot_time = session.scalar(
                select(func.count())
                .select_from(PortfolioSnapshotRecord)
                .where(
                    PortfolioSnapshotRecord.portfolio_id == portfolio.id,
                    PortfolioSnapshotRecord.as_of == snapshot.as_of,
                )
            )
            if versions_at_snapshot_time and versions_at_snapshot_time > 1:
                raise LookupError(
                    "portfolio has conflicting snapshot versions at the same timestamp"
                )
            source_metadata = snapshot.source_metadata
            metadata_holdings: list[dict[str, object]] | None = None
            if isinstance(source_metadata, dict):
                raw_holdings = source_metadata.get("holdings")
                if isinstance(raw_holdings, list):
                    metadata_holdings = [row for row in raw_holdings if isinstance(row, dict)]
            rows = session.execute(
                select(HoldingSnapshotRecord, InstrumentRecord.ticker)
                .join(
                    InstrumentRecord,
                    InstrumentRecord.id == HoldingSnapshotRecord.instrument_id,
                )
                .where(HoldingSnapshotRecord.snapshot_id == snapshot.id)
                .order_by(HoldingSnapshotRecord.market_value.desc())
            ).all()
            if metadata_holdings is not None:
                # JSON source facts are serialized Decimals, so preserve their
                # precision and settlement fields instead of replacing them
                # with the narrower Numeric projection columns.
                holdings = [dict(row) for row in metadata_holdings]
            else:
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
            warnings = ["database_snapshot", "read_only", "no_trading_action_called"]
            if isinstance(source_metadata, dict):
                source_warnings = source_metadata.get("warnings")
                if isinstance(source_warnings, list):
                    warnings.extend(str(warning) for warning in source_warnings if warning)
            if snapshot.calculation_version.startswith("provider-v1:"):
                warnings.append("legacy_provider_snapshot_unverified")
            snapshot_projection = dict(source_metadata) if isinstance(source_metadata, dict) else {}
            snapshot_projection.update(
                {
                    "as_of": self._utc(snapshot.as_of),
                    "cash": snapshot_projection.get("cash", snapshot.cash),
                    "market_value": snapshot_projection.get("market_value", snapshot.market_value),
                    "total_value": snapshot_projection.get("total_value", snapshot.total_value),
                    "realized_pnl": snapshot.realized_pnl,
                    "unrealized_pnl": snapshot_projection.get(
                        "unrealized_pnl", snapshot.unrealized_pnl
                    ),
                    "hhi": snapshot_projection.get("hhi", snapshot.hhi),
                    "source_metadata": source_metadata,
                    "holdings": holdings,
                }
            )
            return {
                "provider": self.provider_name,
                "account": portfolio.provider_account_no or portfolio.name,
                "snapshot": snapshot_projection,
                "warnings": list(dict.fromkeys(warnings)),
            }
