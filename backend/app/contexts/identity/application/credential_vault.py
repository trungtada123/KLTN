"""Per-user SSI credential vault and short-lived Trading OTP sessions.

The vault deliberately stores only encrypted credentials. OTP is accepted by the
session endpoint and is never persisted or included in logs/responses.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import NoReturn

from app.db.models import ProviderAuthSessionRecord, ProviderCredentialRecord, UserRecord
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session


class ProviderService(StrEnum):
    FCDATA = "fcdata"
    TRADING = "trading"


@dataclass(frozen=True, slots=True)
class SsiCredentials:
    consumer_id: str
    consumer_secret: str
    public_key: str
    private_key: str
    api_key: str | None = None
    api_secret: str | None = None


@dataclass(frozen=True, slots=True)
class StoredCredential:
    user_id: str
    service: ProviderService
    fingerprint: str
    ciphertext: str
    key_version: str
    created_at: datetime
    revoked_at: datetime | None = None


@dataclass(slots=True)
class TradingSession:
    id: str
    user_id: str
    service: ProviderService
    credential_fingerprint: str
    status: str
    expires_at: datetime
    otp_attempts: int = 0
    otp_transaction_id: str | None = None
    access_token_ciphertext: str | None = None
    refresh_token_ciphertext: str | None = None
    error: str | None = None


class CredentialCipher:
    """Fernet wrapper. A master key must be provided outside the repository."""

    def __init__(self, key: str | None = None) -> None:
        self._key = key or os.getenv("CREDENTIAL_ENCRYPTION_KEY")
        if not self._key:
            raise RuntimeError("CREDENTIAL_ENCRYPTION_KEY is required to store SSI credentials")
        try:
            from cryptography.fernet import Fernet
        except ImportError as exc:  # pragma: no cover - dependency installation concern
            raise RuntimeError("cryptography is required for SSI credential encryption") from exc
        self._fernet = Fernet(self._key.encode("ascii"))

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt(self, value: str) -> str:
        return self._fernet.decrypt(value.encode("ascii")).decode("utf-8")


def credential_fingerprint(credentials: SsiCredentials) -> str:
    identity = "\x1f".join((credentials.api_key or credentials.consumer_id, credentials.public_key))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _encode_credentials(credentials: SsiCredentials) -> str:
    """Serialize the encrypted payload structurally so secrets cannot corrupt fields."""
    return json.dumps(
        {
            "consumer_id": credentials.consumer_id,
            "consumer_secret": credentials.consumer_secret,
            "public_key": credentials.public_key,
            "private_key": credentials.private_key,
            "api_key": credentials.api_key,
            "api_secret": credentials.api_secret,
        },
        separators=(",", ":"),
        ensure_ascii=True,
    )


def _decode_credentials(ciphertext: str, cipher: CredentialCipher) -> SsiCredentials:
    """Read v2 JSON and the pre-v2 delimiter format during key rotation."""
    plaintext = cipher.decrypt(ciphertext)
    try:
        values = json.loads(plaintext)
    except json.JSONDecodeError:
        legacy = plaintext.split("\x1f")
        if len(legacy) not in (4, 6):
            raise RuntimeError("stored SSI credential payload is invalid") from None
        extras = legacy[4:6] if len(legacy) == 6 else (None, None)
        return SsiCredentials(*legacy[:4], *(extras[0] or None, extras[1] or None))
    if not isinstance(values, dict):
        raise RuntimeError("stored SSI credential payload is invalid")
    required = ("consumer_id", "consumer_secret", "public_key", "private_key")
    if any(not isinstance(values.get(key), str) for key in required):
        raise RuntimeError("stored SSI credential payload is invalid")
    optional = (values.get("api_key"), values.get("api_secret"))
    if any(value is not None and not isinstance(value, str) for value in optional):
        raise RuntimeError("stored SSI credential payload is invalid")
    return SsiCredentials(*[values[key] for key in required], *optional)


class InMemoryCredentialVault:
    """Development implementation; replace storage with encrypted PostgreSQL columns."""

    def __init__(self, cipher: CredentialCipher | None = None) -> None:
        self._cipher = cipher
        self._credentials: dict[tuple[str, ProviderService], StoredCredential] = {}
        self._sessions: dict[str, TradingSession] = {}

    def save(
        self, user_id: str, service: ProviderService, credentials: SsiCredentials
    ) -> StoredCredential:
        if self._cipher is None:
            raise RuntimeError("credential encryption is not configured")
        previous = self.get(user_id, service)
        fingerprint = credential_fingerprint(credentials)
        ciphertext = self._cipher.encrypt(_encode_credentials(credentials))
        stored = StoredCredential(
            user_id, service, fingerprint, ciphertext, "v2", datetime.now(UTC)
        )
        self._credentials[(user_id, service)] = stored
        if previous is None or previous[1] != credentials:
            self._revoke_session_tokens(user_id, service)
        return stored

    def _revoke_session_tokens(self, user_id: str, service: ProviderService) -> None:
        for session in self._sessions.values():
            if session.user_id == user_id and session.service == service:
                session.status = "revoked"
                session.access_token_ciphertext = None
                session.refresh_token_ciphertext = None

    def get(
        self, user_id: str, service: ProviderService
    ) -> tuple[StoredCredential, SsiCredentials] | None:
        stored = self._credentials.get((user_id, service))
        if stored is None or stored.revoked_at is not None:
            return None
        if self._cipher is None:
            raise RuntimeError("credential encryption is not configured")
        clear = _decode_credentials(stored.ciphertext, self._cipher)
        return stored, clear

    def status(self, user_id: str, service: ProviderService) -> StoredCredential | None:
        stored = self._credentials.get((user_id, service))
        return stored if stored and stored.revoked_at is None else None

    def revoke(self, user_id: str, service: ProviderService) -> bool:
        stored = self.status(user_id, service)
        if stored is None:
            return False
        self._credentials[(user_id, service)] = StoredCredential(
            user_id=stored.user_id,
            service=stored.service,
            fingerprint=stored.fingerprint,
            ciphertext=stored.ciphertext,
            key_version=stored.key_version,
            created_at=stored.created_at,
            revoked_at=datetime.now(UTC),
        )
        self._revoke_session_tokens(user_id, service)
        return True

    def start_trading_session(self, user_id: str) -> TradingSession:
        item = self.get(user_id, ProviderService.TRADING)
        if item is None:
            raise LookupError("trading credentials are not configured")
        session = TradingSession(
            id="ts_" + secrets.token_urlsafe(18),
            user_id=user_id,
            service=ProviderService.TRADING,
            credential_fingerprint=item[0].fingerprint,
            status="otp_required",
            expires_at=datetime.now(UTC) + timedelta(seconds=120),
        )
        self._sessions[session.id] = session
        return session

    def start_fcdata_session(
        self, user_id: str, *, system_fingerprint: str | None = None
    ) -> TradingSession:
        # FCData is system-scoped in production; the legacy lookup remains for
        # fixture/tests that explicitly store a user-scoped credential.
        item = self.get(user_id, ProviderService.FCDATA)
        if system_fingerprint is None and item is None:
            raise LookupError("FCData credentials are not configured")
        session = TradingSession(
            id="fs_" + secrets.token_urlsafe(18),
            user_id=user_id,
            service=ProviderService.FCDATA,
            credential_fingerprint=(
                system_fingerprint if system_fingerprint is not None else item[0].fingerprint
            ),
            status="token_required",
            expires_at=datetime.now(UTC) + timedelta(seconds=120),
        )
        self._sessions[session.id] = session
        return session

    def verify_otp(
        self,
        session_id: str,
        user_id: str,
        otp: str,
        *,
        fixture_mode: bool = True,
    ) -> TradingSession:
        session = self._sessions.get(session_id)
        if (
            session is None
            or session.user_id != user_id
            or session.service != ProviderService.TRADING
            or session.status == "revoked"
        ):
            raise LookupError("trading session not found")
        if datetime.now(UTC) >= session.expires_at:
            session.status = "expired"
            raise ValueError("trading session expired")
        if session.otp_attempts >= 5:
            session.status = "locked"
            raise ValueError("too many OTP attempts")
        session.otp_attempts += 1
        if len(otp.strip()) < 4 or len(otp.strip()) > 8 or not otp.strip().isdigit():
            session.status = "otp_required"
            raise ValueError("invalid OTP format")
        # In live mode this method only validates/counts the attempt. The
        # session becomes authenticated exclusively after SSI returns a real
        # access token; never place a fixture token in a live session.
        if not fixture_mode:
            session.status = "otp_required"
            return session
        session.status = "authenticated_fixture"
        if self._cipher is None:
            raise RuntimeError("credential encryption is not configured")
        session.access_token_ciphertext = self._cipher.encrypt(
            "fixture-token-" + secrets.token_urlsafe(12)
        )
        return session

    def set_otp_transaction(
        self, session_id: str, user_id: str, transaction_id: str
    ) -> TradingSession:
        session = self.session(session_id, user_id)
        if (
            session is None
            or session.service != ProviderService.TRADING
            or session.status != "otp_required"
        ):
            raise LookupError("trading session not found")
        if not transaction_id.strip():
            raise ValueError("OTP transaction ID is required")
        session.otp_transaction_id = transaction_id.strip()
        return session

    def authenticate_session(
        self,
        session_id: str,
        user_id: str,
        access_token: str,
        refresh_token: str | None = None,
        *,
        expires_at: datetime | None = None,
        allow_expired: bool = False,
    ) -> TradingSession:
        """Persist tokens returned by the real SSI OTP exchange encrypted."""
        session = self.session(session_id, user_id)
        if session is None or session.status == "revoked":
            raise LookupError("trading session not found")
        if not access_token.strip():
            raise ValueError("access token is required")
        if not allow_expired and datetime.now(UTC) >= session.expires_at:
            session.status = "expired"
            raise ValueError("trading session expired")
        if self._cipher is None:
            raise RuntimeError("credential encryption is not configured")
        session.access_token_ciphertext = self._cipher.encrypt(access_token)
        session.refresh_token_ciphertext = (
            self._cipher.encrypt(refresh_token) if refresh_token else None
        )
        if expires_at is not None:
            session.expires_at = _utc(expires_at)
        session.status = "authenticated"
        session.error = None
        return session

    def session(self, session_id: str, user_id: str) -> TradingSession | None:
        session = self._sessions.get(session_id)
        return session if session and session.user_id == user_id else None

    def latest_authenticated_session_id(self, user_id: str, service: ProviderService) -> str | None:
        now = datetime.now(UTC)
        return next(
            (
                session.id
                for session in reversed(tuple(self._sessions.values()))
                if session.user_id == user_id
                and session.service == service
                and session.status == "authenticated"
                and now < _utc(session.expires_at)
                and session.access_token_ciphertext
            ),
            None,
        )

    def access_token(
        self,
        session_id: str,
        user_id: str,
        service: ProviderService = ProviderService.TRADING,
    ) -> str | None:
        """Decrypt a live token only for a server-side caller."""
        session = self.session(session_id, user_id)
        current = self.status(user_id, service) if service == ProviderService.TRADING else None
        if (
            session is None
            or session.service != service
            or session.status != "authenticated"
            or datetime.now(UTC) >= session.expires_at
            or service == ProviderService.TRADING
            and (current is None or session.credential_fingerprint != current.fingerprint)
        ):
            return None
        if not session.access_token_ciphertext or self._cipher is None:
            return None
        return self._cipher.decrypt(session.access_token_ciphertext)

    def refresh_token(
        self,
        session_id: str,
        user_id: str,
        service: ProviderService = ProviderService.TRADING,
    ) -> str | None:
        session = self.session(session_id, user_id)
        current = self.status(user_id, service) if service == ProviderService.TRADING else None
        if session is None or session.service != service or session.status != "authenticated":
            return None
        if service == ProviderService.TRADING and (
            current is None or session.credential_fingerprint != current.fingerprint
        ):
            return None
        if not session.refresh_token_ciphertext or self._cipher is None:
            return None
        return self._cipher.decrypt(session.refresh_token_ciphertext)


class SqlAlchemyCredentialVault:
    """Durable vault that keeps provider secrets encrypted at rest."""

    def __init__(self, db: Session, cipher: CredentialCipher) -> None:
        self.db = db
        self._cipher = cipher

    def _ensure_user(self, user_id: str) -> None:
        if self.db.get(UserRecord, user_id) is None:
            self.db.add(
                UserRecord(
                    id=user_id,
                    display_name=user_id,
                    created_at=datetime.now(UTC),
                )
            )
            self.db.flush()

    @staticmethod
    def _stored(record: ProviderCredentialRecord) -> StoredCredential:
        return StoredCredential(
            user_id=record.user_id,
            service=ProviderService(record.service),
            fingerprint=record.fingerprint,
            ciphertext=record.ciphertext,
            key_version=record.key_version,
            created_at=record.created_at,
            revoked_at=record.revoked_at,
        )

    @staticmethod
    def _session(record: ProviderAuthSessionRecord) -> TradingSession:
        return TradingSession(
            id=record.id,
            user_id=record.user_id,
            service=ProviderService(record.service),
            credential_fingerprint="",
            status=record.status,
            expires_at=record.expires_at,
            otp_attempts=record.otp_attempts,
            otp_transaction_id=record.otp_transaction_id,
            access_token_ciphertext=record.access_token_ciphertext,
            refresh_token_ciphertext=record.refresh_token_ciphertext,
            error=record.last_error_code,
        )

    def save(
        self, user_id: str, service: ProviderService, credentials: SsiCredentials
    ) -> StoredCredential:
        self._ensure_user(user_id)
        previous_credentials = self.get(user_id, service)
        now = datetime.now(UTC)
        fingerprint = credential_fingerprint(credentials)
        existing = self.db.scalar(
            select(ProviderCredentialRecord).where(
                ProviderCredentialRecord.user_id == user_id,
                ProviderCredentialRecord.service == service.value,
                ProviderCredentialRecord.fingerprint == fingerprint,
            )
        )
        previous = self.db.scalars(
            select(ProviderCredentialRecord).where(
                ProviderCredentialRecord.user_id == user_id,
                ProviderCredentialRecord.service == service.value,
                ProviderCredentialRecord.revoked_at.is_(None),
            )
        ).all()
        for record in previous:
            if existing is None or record.id != existing.id:
                record.revoked_at = now
        ciphertext = self._cipher.encrypt(_encode_credentials(credentials))
        if existing is None:
            record = ProviderCredentialRecord(
                user_id=user_id,
                service=service.value,
                ciphertext=ciphertext,
                key_version="v2",
                fingerprint=fingerprint,
                created_at=now,
            )
            self.db.add(record)
        else:
            record = existing
            record.ciphertext = ciphertext
            record.key_version = "v2"
            record.created_at = now
            record.revoked_at = None
        if previous_credentials is None or previous_credentials[1] != credentials:
            self.db.execute(
                update(ProviderAuthSessionRecord)
                .where(
                    ProviderAuthSessionRecord.user_id == user_id,
                    ProviderAuthSessionRecord.service == service.value,
                )
                .values(
                    status="revoked", access_token_ciphertext=None, refresh_token_ciphertext=None
                )
                .execution_options(synchronize_session=False)
            )
        self.db.commit()
        self.db.refresh(record)
        return self._stored(record)

    def get(
        self, user_id: str, service: ProviderService
    ) -> tuple[StoredCredential, SsiCredentials] | None:
        record = self.db.scalar(
            select(ProviderCredentialRecord)
            .where(
                ProviderCredentialRecord.user_id == user_id,
                ProviderCredentialRecord.service == service.value,
                ProviderCredentialRecord.revoked_at.is_(None),
            )
            .order_by(ProviderCredentialRecord.created_at.desc())
            .execution_options(populate_existing=True)
        )
        if record is None:
            return None
        return self._stored(record), _decode_credentials(record.ciphertext, self._cipher)

    def status(self, user_id: str, service: ProviderService) -> StoredCredential | None:
        item = self.get(user_id, service)
        return item[0] if item else None

    @staticmethod
    def _active_credential():
        credential_matches = (
            select(ProviderCredentialRecord.id)
            .where(
                ProviderCredentialRecord.id == ProviderAuthSessionRecord.credential_id,
                ProviderCredentialRecord.user_id == ProviderAuthSessionRecord.user_id,
                ProviderCredentialRecord.service == ProviderAuthSessionRecord.service,
                ProviderCredentialRecord.revoked_at.is_(None),
            )
            .exists()
        )
        return or_(
            credential_matches,
            and_(
                ProviderAuthSessionRecord.service == ProviderService.FCDATA.value,
                ProviderAuthSessionRecord.credential_id.is_(None),
            ),
        )

    def revoke(self, user_id: str, service: ProviderService) -> bool:
        revoked_id = self.db.scalar(
            update(ProviderCredentialRecord)
            .where(
                ProviderCredentialRecord.user_id == user_id,
                ProviderCredentialRecord.service == service.value,
                ProviderCredentialRecord.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
            .returning(ProviderCredentialRecord.id)
            .execution_options(synchronize_session=False)
        )
        self.db.execute(
            update(ProviderAuthSessionRecord)
            .where(
                ProviderAuthSessionRecord.user_id == user_id,
                ProviderAuthSessionRecord.service == service.value,
            )
            .values(status="revoked", access_token_ciphertext=None, refresh_token_ciphertext=None)
            .execution_options(synchronize_session=False)
        )
        self.db.commit()
        self.db.expire_all()
        return revoked_id is not None

    def start_trading_session(self, user_id: str) -> TradingSession:
        item = self.get(user_id, ProviderService.TRADING)
        if item is None:
            raise LookupError("trading credentials are not configured")
        record = ProviderAuthSessionRecord(
            id="ts_" + secrets.token_urlsafe(18),
            user_id=user_id,
            credential_id=self.db.scalar(
                select(ProviderCredentialRecord.id).where(
                    ProviderCredentialRecord.user_id == user_id,
                    ProviderCredentialRecord.service == ProviderService.TRADING.value,
                    ProviderCredentialRecord.revoked_at.is_(None),
                )
            ),
            service=ProviderService.TRADING.value,
            status="otp_required",
            otp_attempts=0,
            created_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(seconds=120),
        )
        self.db.add(record)
        self.db.commit()
        return self._session(record)

    def start_fcdata_session(
        self, user_id: str, *, system_fingerprint: str | None = None
    ) -> TradingSession:
        # FCData credentials are owned by the application, so no user
        # credential row is required when a system fingerprint is supplied.
        item = self.get(user_id, ProviderService.FCDATA)
        if system_fingerprint is None and item is None:
            raise LookupError("FCData credentials are not configured")
        # A first-time public-data client (including a Telegram chat) has not
        # saved personal credentials, so its session owner may not exist yet.
        self._ensure_user(user_id)
        record = ProviderAuthSessionRecord(
            id="fs_" + secrets.token_urlsafe(18),
            user_id=user_id,
            credential_id=(
                self.db.scalar(
                    select(ProviderCredentialRecord.id).where(
                        ProviderCredentialRecord.user_id == user_id,
                        ProviderCredentialRecord.service == ProviderService.FCDATA.value,
                        ProviderCredentialRecord.revoked_at.is_(None),
                    )
                )
                if system_fingerprint is None
                else None
            ),
            service=ProviderService.FCDATA.value,
            status="token_required",
            otp_attempts=0,
            created_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(seconds=120),
        )
        self.db.add(record)
        self.db.commit()
        return self._session(record)

    def verify_otp(
        self,
        session_id: str,
        user_id: str,
        otp: str,
        *,
        fixture_mode: bool = True,
    ) -> TradingSession:
        now = datetime.now(UTC)
        clean_otp = otp.strip()
        valid_format = 4 <= len(clean_otp) <= 8 and clean_otp.isdigit()
        values = {
            "otp_attempts": ProviderAuthSessionRecord.otp_attempts + 1,
            "status": "authenticated_fixture" if fixture_mode and valid_format else "otp_required",
        }
        if fixture_mode and valid_format:
            values["access_token_ciphertext"] = self._cipher.encrypt(
                "fixture-token-" + secrets.token_urlsafe(12)
            )
        updated_id = self.db.scalar(
            update(ProviderAuthSessionRecord)
            .where(
                ProviderAuthSessionRecord.id == session_id,
                ProviderAuthSessionRecord.user_id == user_id,
                ProviderAuthSessionRecord.service == ProviderService.TRADING.value,
                ProviderAuthSessionRecord.status == "otp_required",
                ProviderAuthSessionRecord.expires_at > now,
                ProviderAuthSessionRecord.otp_attempts < 5,
                self._active_credential(),
            )
            .values(**values)
            .returning(ProviderAuthSessionRecord.id)
            .execution_options(synchronize_session=False)
        )
        self.db.commit()
        self.db.expire_all()
        if updated_id is None:
            self._raise_session_update_error(session_id, user_id, check_attempts=True)
        if not valid_format:
            raise ValueError("invalid OTP format")
        result = self.session(session_id, user_id)
        if result is None:
            raise LookupError("trading session not found")
        return result

    def _raise_session_update_error(
        self, session_id: str, user_id: str, *, check_attempts: bool = False
    ) -> NoReturn:
        row = self.db.execute(
            select(
                ProviderAuthSessionRecord.status,
                ProviderAuthSessionRecord.expires_at,
                ProviderAuthSessionRecord.otp_attempts,
            ).where(
                ProviderAuthSessionRecord.id == session_id,
                ProviderAuthSessionRecord.user_id == user_id,
                ProviderAuthSessionRecord.status != "revoked",
                self._active_credential(),
            )
        ).first()
        if row is None:
            raise LookupError("trading session not found")
        if datetime.now(UTC) >= _utc(row.expires_at):
            raise ValueError("trading session expired")
        if check_attempts and row.otp_attempts >= 5:
            self.db.execute(
                update(ProviderAuthSessionRecord)
                .where(
                    ProviderAuthSessionRecord.id == session_id,
                    ProviderAuthSessionRecord.user_id == user_id,
                    ProviderAuthSessionRecord.status == "otp_required",
                    ProviderAuthSessionRecord.otp_attempts >= 5,
                    self._active_credential(),
                )
                .values(status="locked")
                .execution_options(synchronize_session=False)
            )
            self.db.commit()
            self.db.expire_all()
            raise ValueError("too many OTP attempts")
        raise LookupError("trading session not found")

    def set_otp_transaction(
        self, session_id: str, user_id: str, transaction_id: str
    ) -> TradingSession:
        if not transaction_id.strip():
            raise ValueError("OTP transaction ID is required")
        updated_id = self.db.scalar(
            update(ProviderAuthSessionRecord)
            .where(
                ProviderAuthSessionRecord.id == session_id,
                ProviderAuthSessionRecord.user_id == user_id,
                ProviderAuthSessionRecord.service == ProviderService.TRADING.value,
                ProviderAuthSessionRecord.status == "otp_required",
                ProviderAuthSessionRecord.expires_at > datetime.now(UTC),
                self._active_credential(),
            )
            .values(otp_transaction_id=transaction_id.strip())
            .returning(ProviderAuthSessionRecord.id)
            .execution_options(synchronize_session=False)
        )
        self.db.commit()
        self.db.expire_all()
        result = self.session(session_id, user_id) if updated_id is not None else None
        if result is None:
            raise LookupError("trading session not found")
        return result

    def authenticate_session(
        self,
        session_id: str,
        user_id: str,
        access_token: str,
        refresh_token: str | None = None,
        *,
        expires_at: datetime | None = None,
        allow_expired: bool = False,
    ) -> TradingSession:
        """Persist real SSI tokens encrypted after the server-side exchange."""
        if not access_token.strip():
            raise ValueError("access token is required")
        now = datetime.now(UTC)
        allowed_statuses = (
            ("authenticated",)
            if allow_expired
            else ("otp_required", "token_required", "authenticated_fixture", "authenticated")
        )
        guards = [
            ProviderAuthSessionRecord.id == session_id,
            ProviderAuthSessionRecord.user_id == user_id,
            ProviderAuthSessionRecord.status.in_(allowed_statuses),
            self._active_credential(),
        ]
        if not allow_expired:
            guards.append(ProviderAuthSessionRecord.expires_at > now)
        values = {
            "access_token_ciphertext": self._cipher.encrypt(access_token),
            "refresh_token_ciphertext": (
                self._cipher.encrypt(refresh_token) if refresh_token else None
            ),
            "status": "authenticated",
            "last_error_code": None,
        }
        if expires_at is not None:
            values["expires_at"] = _utc(expires_at)
        updated_id = self.db.scalar(
            update(ProviderAuthSessionRecord)
            .where(*guards)
            .values(**values)
            .returning(ProviderAuthSessionRecord.id)
            .execution_options(synchronize_session=False)
        )
        self.db.commit()
        self.db.expire_all()
        if updated_id is None:
            self._raise_session_update_error(session_id, user_id)
        result = self.session(session_id, user_id)
        if result is None:
            raise LookupError("trading session not found")
        return result

    def session(self, session_id: str, user_id: str) -> TradingSession | None:
        record = self.db.scalar(
            select(ProviderAuthSessionRecord)
            .where(
                ProviderAuthSessionRecord.id == session_id,
                ProviderAuthSessionRecord.user_id == user_id,
            )
            .execution_options(populate_existing=True)
        )
        return self._session(record) if record else None

    def latest_authenticated_session_id(self, user_id: str, service: ProviderService) -> str | None:
        return self.db.scalar(
            select(ProviderAuthSessionRecord.id)
            .where(
                ProviderAuthSessionRecord.user_id == user_id,
                ProviderAuthSessionRecord.service == service.value,
                ProviderAuthSessionRecord.status == "authenticated",
                ProviderAuthSessionRecord.expires_at > datetime.now(UTC),
                ProviderAuthSessionRecord.access_token_ciphertext.is_not(None),
                self._active_credential(),
            )
            .order_by(ProviderAuthSessionRecord.created_at.desc())
            .limit(1)
        )

    def access_token(
        self,
        session_id: str,
        user_id: str,
        service: ProviderService = ProviderService.TRADING,
    ) -> str | None:
        """Decrypt a live token only for a server-side caller."""
        ciphertext = self.db.scalar(
            select(ProviderAuthSessionRecord.access_token_ciphertext).where(
                ProviderAuthSessionRecord.id == session_id,
                ProviderAuthSessionRecord.user_id == user_id,
                ProviderAuthSessionRecord.service == service.value,
                ProviderAuthSessionRecord.status == "authenticated",
                ProviderAuthSessionRecord.expires_at > datetime.now(UTC),
                self._active_credential(),
            )
        )
        return self._cipher.decrypt(ciphertext) if ciphertext else None

    def refresh_token(
        self,
        session_id: str,
        user_id: str,
        service: ProviderService = ProviderService.TRADING,
    ) -> str | None:
        ciphertext = self.db.scalar(
            select(ProviderAuthSessionRecord.refresh_token_ciphertext).where(
                ProviderAuthSessionRecord.id == session_id,
                ProviderAuthSessionRecord.user_id == user_id,
                ProviderAuthSessionRecord.service == service.value,
                ProviderAuthSessionRecord.status == "authenticated",
                self._active_credential(),
            )
        )
        return self._cipher.decrypt(ciphertext) if ciphertext else None
