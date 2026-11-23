"""Pair a private Telegram user with an existing Astro Fi account."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import secrets

from sqlalchemy import delete, exists, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import AccountLoginRecord, TelegramAccountLinkRecord, UserRecord

CHALLENGE_PATTERN = r"^[A-Za-z0-9_-]{22}$"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 12
LINK_LIFETIME = timedelta(minutes=10)


class TelegramAlreadyLinked(ValueError):
    """An existing binding must be removed from the owner's account first."""


class TelegramLinkProofInvalid(ValueError):
    """The proof is missing, incorrect, expired, superseded, or already used."""


def _proof_hash(challenge: str, code: str) -> str:
    return sha256(f"{challenge}:{code}".encode()).hexdigest()


def begin_link(db: Session, bot_id: str, telegram_user_id: int) -> tuple[str, str]:
    """Return a public locator and a separate proof for the verified private chat."""
    if not (bot_id.isascii() and bot_id.isdigit() and 1 <= len(bot_id) <= 20 and int(bot_id) > 0):
        raise ValueError("Invalid Telegram bot identity")
    if type(telegram_user_id) is not int or not 0 < telegram_user_id < 2**63:
        raise ValueError("Invalid Telegram user identity")

    link = TelegramAccountLinkRecord
    now = datetime.now(UTC)
    challenge = secrets.token_urlsafe(16)
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    pending = {"challenge": challenge, "code_hash": _proof_hash(challenge, code),
               "expires_at": now + LINK_LIFETIME}
    db.execute(delete(link).where(link.expires_at <= now))
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    created = db.scalar(
        insert(link).values(bot_id=bot_id, telegram_user_id=telegram_user_id, **pending)
        .on_conflict_do_update(
            index_elements=[link.bot_id, link.telegram_user_id],
            set_=pending,
            where=link.user_id.is_(None),
        )
        .returning(link.challenge)
    )
    db.commit()
    if created is None:
        raise TelegramAlreadyLinked
    return challenge, code


def complete_link(db: Session, user_id: str, challenge: str, code: str) -> None:
    """Verify and consume the proof in the same update that binds the account."""
    link = TelegramAccountLinkRecord
    now = datetime.now(UTC)
    active_account = exists().where(
        AccountLoginRecord.user_id == user_id,
        UserRecord.id == AccountLoginRecord.user_id,
        UserRecord.status == "active",
    )
    try:
        linked_bot = db.scalar(
            update(link).where(
                link.challenge == challenge,
                link.code_hash == _proof_hash(challenge, code.strip().upper()),
                link.expires_at > now,
                link.user_id.is_(None),
                active_account,
            )
            .values(user_id=user_id, linked_at=now, challenge=None, code_hash=None, expires_at=None)
            .returning(link.bot_id)
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise TelegramAlreadyLinked from exc
    if linked_bot is None:
        raise TelegramLinkProofInvalid


def linked_account(db: Session, bot_id: str, telegram_user_id: int) -> tuple[str, datetime] | None:
    """Return an active owner and link generation for the current private chat."""
    link = TelegramAccountLinkRecord
    row = db.execute(
        select(link.user_id, link.linked_at)
        .join(UserRecord, UserRecord.id == link.user_id)
        .where(link.bot_id == bot_id, link.telegram_user_id == telegram_user_id,
               UserRecord.status == "active")
    ).one_or_none()
    return (row.user_id, row.linked_at) if row is not None else None


def has_telegram_link(db: Session, user_id: str) -> bool:
    return bool(db.scalar(select(exists().where(TelegramAccountLinkRecord.user_id == user_id))))


def unlink_telegram(db: Session, user_id: str) -> None:
    db.execute(delete(TelegramAccountLinkRecord).where(TelegramAccountLinkRecord.user_id == user_id))
    db.commit()
