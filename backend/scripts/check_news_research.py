"""Run research-news regressions without private .env or external providers."""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
os.chdir(repo)
sys.path.insert(0, str(repo / "backend"))
os.environ.update(
    DATABASE_URL="sqlite+pysqlite:///:memory:", MARKET_DATA_MODE="fixture",
    QUERY_TRACE_MODE="fixture", CREDENTIAL_STORAGE_MODE="memory",
    NEWS_ENABLED="true", NEWS_MODE="snapshot", NEWS_USE_QDRANT="false",
    LLM_ENABLED="false", TELEGRAM_ENABLED="false", SSI_LIVE_ENABLED="false",
    FINANCIAL_REPORTS_ENABLED="false", GEMINI_API_KEY="",
    ALLOWED_HOSTS="localhost,127.0.0.1,testserver", CREDENTIAL_ENCRYPTION_KEY="",
)

original_connect = socket.socket.connect


def local_only(self, address, *args, **kwargs):
    if isinstance(address, tuple) and address[0] not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("External provider calls are disabled in this regression command")
    return original_connect(self, address, *args, **kwargs)


socket.socket.connect = local_only
from app.core.config import Settings, get_settings  # noqa: E402

Settings.model_config["env_file"] = None
get_settings.cache_clear()

import pytest  # noqa: E402

raise SystemExit(pytest.main([
    "backend/tests/unit/test_news_evolution_retrieval.py",
    "backend/tests/unit/test_news_research_composition.py",
    "backend/tests/unit/test_news_research_context.py",
    "backend/tests/unit/test_news_synthesis_grounding.py",
    "--tb=short", "-o", "addopts=",
]))
