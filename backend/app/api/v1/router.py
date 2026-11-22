from fastapi import APIRouter

from app.api.v1 import (
    auth,
    conversations,
    credentials,
    financial_reports,
    health,
    identity,
    market,
    market_full,
    market_snapshots,
    portfolio,
    query,
    telegram,
    telegram_account,
    traces,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(identity.router)
api_router.include_router(query.router)
api_router.include_router(conversations.router)
api_router.include_router(financial_reports.router)
api_router.include_router(traces.router)
api_router.include_router(market_full.router)
api_router.include_router(market_snapshots.router)
api_router.include_router(market.router)
api_router.include_router(portfolio.router)
api_router.include_router(credentials.router)
api_router.include_router(telegram.router)
api_router.include_router(telegram_account.router)
