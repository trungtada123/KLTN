"""Operator-only market operations. No user, credentials, portfolio or chat access."""

import hmac
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, select

from app.contexts.market.application.public_quality import reason_code
from app.core.admin_security import (
    COOKIE,
    COOKIE_PATH,
    Admin,
    Database,
    audit,
    auth_version,
    check_origin,
    configured,
    digest,
    verify_password,
)
from app.core.config import get_settings
from app.db.models import (
    AdminAuditRecord,
    AdminLoginGateRecord,
    AdminSessionRecord,
    InstrumentRecord,
    MarketSymbolSyncRecord,
)

router = APIRouter(prefix="/admin", tags=["admin"])


def active_stock_ids():
    from app.contexts.market.infrastructure.full_market_store import FULL_SLUG
    from app.db.models import UniverseMembershipRecord, UniverseVersionRecord

    latest = (
        select(UniverseVersionRecord.id)
        .where(UniverseVersionRecord.slug == FULL_SLUG, UniverseVersionRecord.status == "published")
        .order_by(UniverseVersionRecord.version.desc())
        .limit(1)
        .scalar_subquery()
    )
    return select(UniverseMembershipRecord.instrument_id).where(
        UniverseMembershipRecord.universe_version_id == latest
    )


@router.get("/access")
def access(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"configured": configured()}


class Login(BaseModel):
    username: str
    password: SecretStr


@router.post("/login")
def login(payload: Login, request: Request, response: Response, db: Database):
    check_origin(request)
    if not configured():
        raise HTTPException(503, "Khu quản trị chưa được cấu hình bởi người vận hành.")
    now = datetime.now(UTC)
    # Seeded by migration; row lock serializes the shared throttle across API workers.
    gate = db.get(AdminLoginGateRecord, "global", with_for_update=True)
    if gate is None:
        raise HTTPException(503, "Cần chạy migration trước khi đăng nhập quản trị.")
    from app.core.admin_security import utc

    if utc(gate.window_started_at) + timedelta(minutes=15) <= now:
        gate.window_started_at, gate.attempts = now, 0
    if gate.attempts >= 20:
        raise HTTPException(
            429, "Đã giới hạn đăng nhập; vui lòng thử lại sau.", headers={"Retry-After": "900"}
        )
    gate.attempts += 1
    db.commit()
    settings = get_settings()
    valid = verify_password(
        payload.password.get_secret_value(), settings.admin_password_hash.get_secret_value()
    )
    if not valid or not hmac.compare_digest(
        payload.username.encode(), settings.admin_username.encode()
    ):
        audit(db, "login", "denied")
        db.commit()
        raise HTTPException(401, "Thông tin đăng nhập không hợp lệ.")
    previous = request.cookies.get(COOKIE, "")
    if previous:
        db.execute(
            delete(AdminSessionRecord).where(AdminSessionRecord.token_hash == digest(previous))
        )
    db.execute(delete(AdminSessionRecord).where(AdminSessionRecord.expires_at <= now))
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    expires = now + timedelta(minutes=settings.admin_session_minutes)
    db.add(
        AdminSessionRecord(
            token_hash=digest(token),
            csrf_token=csrf,
            auth_version=auth_version(),
            created_at=now,
            last_seen_at=now,
            expires_at=expires,
        )
    )
    audit(db, "login", "success", actor=settings.admin_username)
    db.commit()
    response.set_cookie(
        COOKIE,
        token,
        max_age=settings.admin_session_minutes * 60,
        path=COOKIE_PATH,
        httponly=True,
        secure=settings.admin_cookie_secure,
        samesite="strict",
    )
    response.headers["Cache-Control"] = "no-store"
    return {
        "username": settings.admin_username,
        "csrf_token": csrf,
        "expires_at": expires,
        "idle_minutes": settings.admin_idle_minutes,
    }


@router.get("/session")
def session(current: Admin, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {
        "username": get_settings().admin_username,
        "csrf_token": current.csrf_token,
        "expires_at": current.expires_at,
        "idle_minutes": get_settings().admin_idle_minutes,
    }


@router.post("/logout", status_code=204)
def logout(current: Admin, db: Database, response: Response):
    db.delete(current)
    audit(db, "logout", "success", actor=get_settings().admin_username)
    db.commit()
    response.delete_cookie(
        COOKIE,
        path=COOKIE_PATH,
        httponly=True,
        secure=get_settings().admin_cookie_secure,
        samesite="strict",
    )


@router.get("/market/status")
def market_status(current: Admin, db: Database):
    from app.api.v1.admin_services import main_market_status, ssi_observation
    from app.api.v1.market_full import read_market_status

    settings = get_settings()
    market = read_market_status(db, operational=True)
    observed = main_market_status(settings.admin_market_api_url)
    market["enabled"] = observed["enabled"]
    return {
        "market": market,
        "enabled_source": observed["source"],
        "ssi": ssi_observation(db, datetime.now(UTC), market=market),
        "policy": {
            "history_start": settings.market_history_start.isoformat(),
            "requests_per_second": settings.market_request_rate,
            "concurrency": settings.market_concurrency,
            "quote_retention_days": settings.market_quote_retention_days,
            "scope": "stocks_only",
        },
    }


@router.get("/market/etl-runs")
def runs(current: Admin, db: Database, limit: int = Query(default=20, ge=1, le=100)):
    from app.api.v1.market_snapshots import etl_runs

    return etl_runs(db, limit)


@router.get("/market/snapshots")
def snapshots(current: Admin, db: Database, limit: int = Query(default=20, ge=1, le=100)):
    from app.api.v1.market_snapshots import list_market_snapshots

    return list_market_snapshots(db, limit, mode="published")


@router.get("/market/snapshots/{snapshot_id}/history/{ticker}")
def snapshot_history(snapshot_id: str, ticker: str, current: Admin, db: Database):
    from app.api.v1.market_snapshots import read_snapshot_history

    return read_snapshot_history(db, snapshot_id, ticker, allow_fixture=False)


@router.get("/market/checkpoints")
def checkpoints(
    current: Admin,
    db: Database,
    status: str = Query(default="retry", pattern="^(retry|pending|no_data|ready)$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
):
    from sqlalchemy import func

    query = (
        select(InstrumentRecord.ticker, InstrumentRecord.exchange, MarketSymbolSyncRecord)
        .join(MarketSymbolSyncRecord, InstrumentRecord.id == MarketSymbolSyncRecord.instrument_id)
        .where(InstrumentRecord.id.in_(active_stock_ids()), MarketSymbolSyncRecord.status == status)
    )
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(query.order_by(InstrumentRecord.ticker).offset(offset).limit(limit)).all()
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": [
            {
                "ticker": t,
                "exchange": e,
                "status": s.status,
                "rows": s.rows,
                "last_success_at": s.last_success_at,
                "next_retry_at": s.next_retry_at,
                "error_code": reason_code(s.error_code),
                "rejected_count": s.quality.get("rejected_count", 0),
            }
            for t, e, s in rows
        ],
    }


class RetrySymbols(BaseModel):
    tickers: list[str] = Field(min_length=1, max_length=200)


@router.post("/market/retry")
def retry_symbols(payload: RetrySymbols, current: Admin, db: Database):
    tickers = sorted(set(payload.tickers))
    if any(not t.isascii() or not t.isalnum() or len(t) > 16 for t in tickers):
        raise HTTPException(422, "Chỉ chấp nhận mã cổ phiếu hợp lệ.")
    rows = db.execute(
        select(InstrumentRecord.ticker, MarketSymbolSyncRecord)
        .join(MarketSymbolSyncRecord, InstrumentRecord.id == MarketSymbolSyncRecord.instrument_id)
        .where(
            InstrumentRecord.ticker.in_(tickers),
            InstrumentRecord.id.in_(active_stock_ids()),
            MarketSymbolSyncRecord.status == "retry",
        )
        .with_for_update(of=MarketSymbolSyncRecord)
    ).all()
    updated = []
    now = datetime.now(UTC)
    for ticker, checkpoint in rows:
        checkpoint.next_retry_at = now
        updated.append(ticker)
    audit(
        db,
        "retry_failed_symbols",
        "queued" if updated else "no_change",
        actor=get_settings().admin_username,
        targets=sorted(updated),
    )
    db.commit()
    return {
        "queued": sorted(updated),
        "skipped": sorted(set(tickers) - set(updated)),
        "message": "Đã xếp mã lỗi đến lượt thử lại; collector vẫn giữ giới hạn tốc độ.",
    }


@router.get("/audit")
def audit_events(current: Admin, db: Database, limit: int = Query(default=50, ge=1, le=200)):
    from app.contexts.news.infrastructure.worker_control import read_worker_control

    rss_request = read_worker_control(db).get("request")
    rows = db.scalars(
        select(AdminAuditRecord)
        .order_by(AdminAuditRecord.created_at.desc(), AdminAuditRecord.id.desc())
        .limit(limit)
    ).all()
    return {
        "events": [
            {
                "id": row.id,
                "created_at": row.created_at,
                "actor": row.actor,
                "action": row.action,
                "outcome": row.outcome,
                "targets": row.targets,
                "execution": {
                    "status": rss_request["status"],
                    "outcome": rss_request["outcome"],
                    "completed_at": rss_request["completed_at"],
                } if (
                    row.action == "refresh_rss" and rss_request
                    and rss_request["id"] in row.targets
                ) else None,
            }
            for row in rows
        ]
    }
