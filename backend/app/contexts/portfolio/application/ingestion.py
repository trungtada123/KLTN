from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from app.contexts.market.application.ports import MarketDataProvider
from app.contexts.portfolio.domain.provider_models import ProviderPortfolio
from app.db.models import (
    HoldingSnapshotRecord,
    InstrumentRecord,
    PortfolioRecord,
    PortfolioSnapshotRecord,
    UserRecord,
)
from sqlalchemy import select
from sqlalchemy.orm import Session


@dataclass(frozen=True, slots=True)
class PortfolioIngestionResult:
    portfolio_id: str
    snapshot_id: str
    inserted: bool
    holdings_seen: int


def _hash_payload(payload: object) -> str:
    canonical = json.dumps(payload, default=str, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def persist_provider_snapshot(
    session: Session,
    *,
    user_id: str,
    portfolio: ProviderPortfolio,
    market: MarketDataProvider,
    as_of: datetime,
    portfolio_name: str = "SSI Trading",
) -> PortfolioIngestionResult:
    """Persist one normalized, read-only provider snapshot idempotently.

    Provider snapshots are kept separate from the transaction ledger by using a
    distinct calculation version. They can populate the read-only portfolio UI
    without pretending that SSI positions are local trade transactions.
    """
    user = session.get(UserRecord, user_id)
    if user is None:
        session.add(
            UserRecord(
                id=user_id,
                display_name=user_id,
                created_at=datetime.now(UTC),
            )
        )
        session.flush()
    portfolio_record = session.scalar(
        select(PortfolioRecord).where(
            PortfolioRecord.user_id == user_id,
            PortfolioRecord.name == portfolio_name,
        )
    )
    if portfolio_record is None:
        portfolio_record = PortfolioRecord(
            user_id=user_id,
            name=portfolio_name,
            provider_account_no=portfolio.account,
            created_at=datetime.now(UTC),
        )
        session.add(portfolio_record)
        session.flush()
    elif (
        portfolio.account
        and portfolio_record.provider_account_no
        and portfolio.account != portfolio_record.provider_account_no
    ):
        raise ValueError("provider account does not match the existing portfolio")
    elif portfolio.account and portfolio_record.provider_account_no is None:
        portfolio_record.provider_account_no = portfolio.account

    rows: list[dict[str, object]] = []
    market_value = Decimal("0")
    for position in portfolio.positions:
        instrument = session.scalar(
            select(InstrumentRecord).where(InstrumentRecord.ticker == position.ticker.upper())
        )
        if instrument is None:
            raise LookupError(f"instrument is not seeded: {position.ticker.upper()}")
        price = position.market_price or market.latest(position.ticker).price
        value = position.market_value or position.quantity * price
        pnl = (price - position.average_cost) * position.quantity
        market_value += value
        rows.append(
            {
                "instrument_id": instrument.id,
                "ticker": instrument.ticker,
                "quantity": position.quantity,
                "average_cost": position.average_cost,
                "market_price": price,
                "market_value": value,
                "unrealized_pnl": pnl,
            }
        )
    total_value = portfolio.cash + market_value
    hhi = Decimal("0")
    for row in rows:
        weight = row["market_value"] / total_value if total_value else Decimal("0")
        row["weight"] = weight
        hhi += weight * weight
    payload_hash = _hash_payload(
        {
            "source": portfolio.source,
            "account": portfolio.account,
            "cash": portfolio.cash,
            "rows": rows,
        }
    )
    calculation_version = f"provider-v1:{payload_hash[:16]}"
    existing = session.scalar(
        select(PortfolioSnapshotRecord).where(
            PortfolioSnapshotRecord.portfolio_id == portfolio_record.id,
            PortfolioSnapshotRecord.as_of == as_of,
            PortfolioSnapshotRecord.calculation_version == calculation_version,
        )
    )
    if existing is not None:
        return PortfolioIngestionResult(
            portfolio_id=portfolio_record.id,
            snapshot_id=existing.id,
            inserted=False,
            holdings_seen=len(rows),
        )

    snapshot = PortfolioSnapshotRecord(
        portfolio_id=portfolio_record.id,
        as_of=as_of,
        cash=portfolio.cash,
        market_value=market_value,
        total_value=total_value,
        realized_pnl=Decimal("0"),
        unrealized_pnl=sum((row["unrealized_pnl"] for row in rows), Decimal("0")),
        hhi=hhi,
        calculation_version=calculation_version,
        ledger_through_sequence=0,
        ledger_hash=payload_hash,
    )
    session.add(snapshot)
    session.flush()
    for row in rows:
        session.add(
            HoldingSnapshotRecord(
                snapshot_id=snapshot.id,
                instrument_id=row["instrument_id"],
                quantity=row["quantity"],
                average_cost=row["average_cost"],
                market_price=row["market_price"],
                market_value=row["market_value"],
                unrealized_pnl=row["unrealized_pnl"],
                weight=row["weight"],
            )
        )
    session.commit()
    return PortfolioIngestionResult(
        portfolio_id=portfolio_record.id,
        snapshot_id=snapshot.id,
        inserted=True,
        holdings_seen=len(rows),
    )
