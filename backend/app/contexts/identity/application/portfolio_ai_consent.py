"""One durable consent decision per authenticated Astro Fi account."""

from datetime import UTC, datetime

from app.db.models import AccountLoginRecord
from sqlalchemy import select, update
from sqlalchemy.orm import Session


def portfolio_ai_allowed(db: Session, user_id: str) -> bool:
    return db.scalar(
        select(AccountLoginRecord.portfolio_ai_consented_at)
        .where(AccountLoginRecord.user_id == user_id)
    ) is not None


def set_portfolio_ai_consent(db: Session, user_id: str, allowed: bool) -> None:
    statement = update(AccountLoginRecord).where(AccountLoginRecord.user_id == user_id)
    if allowed:
        statement = statement.where(AccountLoginRecord.portfolio_ai_consented_at.is_(None))
    db.execute(statement.values(portfolio_ai_consented_at=datetime.now(UTC) if allowed else None))
    db.commit()
