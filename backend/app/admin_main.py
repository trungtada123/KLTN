"""Independent operator API; never mounts user APIs or starts market/LLM workers."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.v1.admin import router
from app.api.v1.admin_financial import router as financial_router
from app.api.v1.admin_news import router as news_router
from app.api.v1.admin_services import router as services_router
from app.core.admin_security import AdminBodyLimitMiddleware
from app.core.config import get_settings, split_csv

settings = get_settings()
app = FastAPI(title="Astro Fi Admin API", version="0.1.0")
app.add_middleware(AdminBodyLimitMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=split_csv(settings.admin_allowed_hosts))
app.add_middleware(
    CORSMiddleware,
    allow_origins=split_csv(settings.admin_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Admin-CSRF"],
)
for admin_router in (router, financial_router, news_router, services_router):
    app.include_router(admin_router, prefix="/api/v1")


@app.middleware("http")
async def admin_response_policy(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and origin not in split_csv(get_settings().admin_origins):
        response = JSONResponse(
            {"detail": "Nguồn yêu cầu quản trị không được phép."}, status_code=403
        )
    else:
        response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.exception_handler(RequestValidationError)
async def safe_validation(request: Request, exc: RequestValidationError):
    return JSONResponse({"detail": "Yêu cầu quản trị không hợp lệ."}, status_code=422)


@app.exception_handler(OperationalError)
async def database_unavailable(request: Request, exc: OperationalError):
    logging.getLogger(__name__).warning("Admin database unavailable (%s)", type(exc.orig).__name__)
    return JSONResponse({"detail": "Chưa kết nối được cơ sở dữ liệu quản trị."}, status_code=503)
