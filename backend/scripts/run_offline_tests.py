"""Run credential and integration regressions without private config/providers."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
os.chdir(repo)
sys.path.insert(0, str(repo / "backend"))
os.environ.update(
    DATABASE_URL="sqlite+pysqlite:///:memory:",
    MARKET_DATA_MODE="fixture",
    QUERY_TRACE_MODE="fixture",
    CREDENTIAL_STORAGE_MODE="memory",
    NEWS_ENABLED="true",
    NEWS_MODE="snapshot",
    NEWS_USE_QDRANT="false",
    LLM_ENABLED="false",
    TELEGRAM_ENABLED="false",
    SSI_LIVE_ENABLED="false",
    FINANCIAL_REPORTS_ENABLED="false",
    GEMINI_API_KEY="",
    GEMINI_POOL_ENABLED="false",
    FINANCIAL_REPORTS_GEMINI_API_KEY="",
    ALLOWED_HOSTS="localhost,127.0.0.1,testserver",
    CREDENTIAL_ENCRYPTION_KEY="",
)
for index in range(1, 6):
    os.environ[f"GEMINI_POOL_KEY_{index}"] = ""

original_connect = socket.socket.connect


def local_only(self, address, *args, **kwargs):
    if isinstance(address, tuple) and address[0] not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("External providers are disabled in credential regressions")
    return original_connect(self, address, *args, **kwargs)


socket.socket.connect = local_only
from app.core.config import Settings, get_settings  # noqa: E402

Settings.model_config["env_file"] = None
get_settings.cache_clear()
import pytest  # noqa: E402

targets = sys.argv[1:] or [
    "backend/tests/unit/test_gemini_pool.py",
    "backend/tests/unit/test_gemini_pool_integration.py",
    "backend/tests/unit/test_query_gemini.py",
    "backend/tests/unit/test_news_synthesis.py",
    "backend/tests/unit/test_news_synthesis_grounding.py",
    "backend/tests/unit/test_financial_reports.py",
    "backend/tests/unit/test_financial_worker_usage.py",
    "backend/tests/unit/test_financial_worker_explicit.py",
    "backend/tests/unit/test_financial_unified_chat.py",
]
if __name__ == "__main__":
    raise SystemExit(pytest.main([*targets, "--tb=short", "-o", "addopts=", "-q"]))
