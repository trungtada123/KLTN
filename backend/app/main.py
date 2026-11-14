import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.v1.router import api_router
from app.core.config import get_settings, split_csv
from app.core.gemini_pool_budget import GeminiPoolBudgetMiddleware
from app.integrations.financial_reports import FinancialReports
from app.integrations.telegram_bot import run_telegram_bot

settings = get_settings()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    reports = FinancialReports(settings)
    _app.state.financial_reports = reports
    report_warmup = (
        asyncio.create_task(asyncio.to_thread(reports.prewarm))
        if settings.financial_reports_enabled and settings.financial_reports_prewarm
        else None
    )
    bot_task = None
    if (
        settings.telegram_runtime_mode == "embedded"
        and settings.telegram_enabled
        and settings.telegram_bot_token.strip()
    ):
        bot_task = asyncio.create_task(run_telegram_bot(settings))
    elif settings.telegram_enabled and not settings.telegram_bot_token.strip():
        logger.warning("Telegram is enabled but TELEGRAM_BOT_TOKEN is empty; bot not started")
    try:
        yield
    finally:
        if bot_task is not None:
            bot_task.cancel()
            try:
                await bot_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                # A channel failure must not turn API shutdown into a failure.
                logger.warning("Telegram adapter stopped: %s", type(exc).__name__)
        if report_warmup is not None:
            await report_warmup
        await asyncio.to_thread(reports.close)


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(GeminiPoolBudgetMiddleware)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=split_csv(settings.allowed_hosts),
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=split_csv(settings.cors_origins) or [settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(api_router, prefix="/api/v1")


@app.get("/", tags=["meta"])
def root() -> dict[str, str]:
    return {"service": settings.app_name, "status": "ok"}
