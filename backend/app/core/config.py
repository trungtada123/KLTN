from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    app_name: str = "finagent"
    app_env: str = "development"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    admin_enabled: bool = False
    admin_username: str = Field(default="operator", pattern=r"^[a-zA-Z0-9_.-]{3,64}$")
    admin_password_hash: SecretStr = Field(default_factory=lambda: SecretStr(""))
    admin_cookie_secure: bool = True
    admin_origins: str = "http://localhost:5174,http://127.0.0.1:5174"
    admin_allowed_hosts: str = "localhost,127.0.0.1,testserver"
    admin_session_minutes: int = Field(default=480, ge=15, le=720)
    admin_idle_minutes: int = Field(default=30, ge=5, le=60)
    admin_financial_release: Path | None = None
    admin_financial_update_receipt: Path | None = None
    admin_financial_operations_status_dir: Path | None = None
    admin_financial_prefect_api_url: str | None = None
    admin_financial_prefect_deployment_id: UUID | None = None
    admin_financial_prefect_deployment_name: str | None = None
    admin_market_api_url: str | None = None
    admin_telegram_state_dir: Path | None = None
    admin_financial_etl_state_dir: Path | None = None
    admin_financial_etl_archive: Path | None = None
    operations_status_dir: Path | None = None
    database_url: str = "postgresql+psycopg://finagent:finagent@localhost:5432/finagent"
    market_data_mode: str = "fixture"
    market_auto_enabled: bool = True
    market_history_start: date = date(2022, 1, 1)
    market_request_rate: float = Field(default=3, ge=0.1, le=10)
    market_concurrency: int = Field(default=4, ge=1, le=8)
    market_overlap_days: int = Field(default=7, ge=1, le=30)
    market_reconcile_days: int = Field(default=7, ge=1, le=30)
    market_close_recheck_minutes: int = Field(default=60, ge=5, le=360)
    market_close_grace_minutes: int = Field(default=240, ge=30, le=720)
    market_discovery_seconds: int = Field(default=21600, ge=60)
    market_retry_seconds: int = Field(default=60, ge=5)
    market_quote_retention_days: int = Field(default=7, ge=1, le=90)
    query_trace_mode: str = "fixture"
    query_router_mode: Literal["legacy", "shadow", "ai"] = "legacy"
    market_query_engine: Literal["legacy", "text_to_sql"] = "legacy"
    query_mixed_financial_enabled: bool = False
    query_synthesis_enabled: bool = True
    credential_storage_mode: str = "memory"
    account_auth_enabled: bool = False
    account_session_seconds: int = Field(default=43200, ge=300, le=604800)
    portfolio_private_auth_enabled: bool = True
    identity_session_secret: SecretStr = Field(default_factory=lambda: SecretStr(""))
    identity_session_seconds: int = Field(default=43200, ge=300, le=604800)
    identity_session_store: Path = Path(".runtime/identity/browser-sessions.sqlite3")
    valkey_url: str = "redis://localhost:6379/0"
    qdrant_url: str = "http://localhost:6333"
    minio_endpoint: str = "localhost:9000"
    minio_bucket: str = "finagent"
    frontend_origin: str = "http://localhost:5173"
    financial_reports_enabled: bool = False
    financial_reports_unified_chat_enabled: bool = False
    financial_reports_ai_dialogue_enabled: bool = True
    financial_reports_prewarm: bool = False
    financial_reports_worker_cpu_threads: int | None = Field(default=None, gt=0)
    financial_reports_explicit_fast_path: bool = False
    financial_reports_targeted_retry: bool = False
    financial_reports_answer_wait_seconds: float = Field(default=300, gt=0, le=300)
    financial_reports_bundle: Path | None = None
    financial_reports_exact_index: Path | None = None
    financial_reports_exact_index_sha256: str = ""
    financial_reports_serving_release_id: str | None = None
    financial_reports_source_history: Path | None = None
    financial_reports_pdf_cache_dir: Path | None = None
    financial_reports_legacy_bundle: Path | None = None
    financial_reports_legacy_exact_index: Path | None = None
    financial_reports_legacy_exact_index_sha256: str = ""
    financial_reports_python: Path | None = None
    financial_reports_gemini_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    financial_reports_gemini_model: str = "gemini-3.1-flash-lite"
    # Comma-separated browser origins/hosts. Keep production values explicit;
    # do not use wildcard CORS or wildcard trusted hosts.
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,https://app.trungai.io.vn"
    allowed_hosts: str = "localhost,127.0.0.1,app.trungai.io.vn,testserver"
    news_enabled: bool = True
    news_live_discovery_enabled: bool = True
    news_mode: str = "live"
    news_searxng_url: str = "http://127.0.0.1:8888"
    news_max_articles: int = 16
    news_timeout_seconds: int = 35
    news_artifact_dir: str = "data/raw/news"
    news_retrieval: str = "semantic"
    news_retrieval_mode: Literal["legacy", "hybrid", "shadow"] = "legacy"
    news_hybrid_candidates: int = Field(default=24, ge=4, le=32)
    news_hybrid_timeout: float = Field(default=3, ge=0.1, le=30)
    news_use_qdrant: bool = False
    news_llm_ranking: bool = False
    news_embedding_model: str = "BAAI/bge-m3"
    news_reranker_model: str = "BAAI/bge-reranker-v2-m3"
    news_model_device: str = "cpu"
    news_worker_interval_seconds: int = Field(default=1800, ge=60, le=86400)
    news_worker_max_articles: int = Field(default=16, ge=1, le=32)
    news_worker_cycle_timeout_seconds: float = Field(default=60, ge=1, le=120)
    news_worker_state_dir: Path = Path(".runtime/news-worker")
    news_worker_archive_enabled: bool = True
    llm_enabled: bool = False
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_market_fallback_model: str = Field(
        default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,127})?$"
    )
    gemini_requests_per_minute: int = Field(
        default=15, ge=0, description="Set to 0 to disable the local per-minute limit"
    )
    gemini_requests_per_day: int = 500
    # Empty numbered slots leave the existing single-key transports unchanged.
    gemini_pool_enabled: bool = False
    gemini_pool_state_path: Path = Path(".runtime/gemini-pool.sqlite3")
    gemini_pool_request_timeout_seconds: float = Field(default=24, ge=1, le=60)
    gemini_pool_turn_timeout_seconds: float = Field(default=90, ge=1, le=120)
    gemini_pool_requests_per_minute: int = Field(default=10, ge=1, le=10000)
    gemini_pool_requests_per_day: int = Field(default=250, ge=1, le=1000000)
    gemini_pool_input_tokens_per_minute: int = Field(default=180000, ge=1)
    gemini_pool_include_legacy: bool = True
    gemini_pool_legacy_main_project: str = ""
    gemini_pool_legacy_financial_project: str = ""
    gemini_pool_key_1: SecretStr = Field(default_factory=lambda: SecretStr(""))
    gemini_pool_project_1: str = ""
    gemini_pool_key_2: SecretStr = Field(default_factory=lambda: SecretStr(""))
    gemini_pool_project_2: str = ""
    gemini_pool_key_3: SecretStr = Field(default_factory=lambda: SecretStr(""))
    gemini_pool_project_3: str = ""
    gemini_pool_key_4: SecretStr = Field(default_factory=lambda: SecretStr(""))
    gemini_pool_project_4: str = ""
    gemini_pool_key_5: SecretStr = Field(default_factory=lambda: SecretStr(""))
    gemini_pool_project_5: str = ""
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_requests_per_minute: int = Field(default=30, ge=1, le=10000)
    telegram_requests_per_day: int = Field(default=500, ge=1, le=1000000)
    telegram_per_chat_per_minute: int = Field(default=5, ge=1, le=60)
    telegram_runtime_mode: str = Field(default="embedded", pattern="^(embedded|worker)$")
    telegram_api_base_url: str = ""
    telegram_web_url: str = "https://app.trungai.io.vn"
    telegram_allowed_chat_ids: str = ""
    telegram_state_path: str = ".runtime/telegram/state.sqlite3"
    telegram_concurrency: int = Field(default=4, ge=1, le=16)
    telegram_queue_size: int = Field(default=64, ge=4, le=512)
    telegram_poll_timeout_seconds: int = Field(default=25, ge=1, le=50)
    telegram_query_timeout_seconds: int = Field(default=90, ge=10, le=180)
    telegram_context_ttl_seconds: int = Field(default=1800, ge=60, le=86400)
    ssi_parquet_enabled: bool = False
    ssi_parquet_read_dsn: SecretStr = Field(default_factory=lambda: SecretStr(""))
    ssi_v3_adjusted_history: bool = False
    ssi_live_enabled: bool = False
    ssi_fcdata_protocol: str = "v3"
    ssi_fcdata_base_url: str = "https://fc-data.ssi.com.vn"
    ssi_fcdata_stream_url: str = "https://fc-datahub.ssi.com.vn/v2.0/signalr"
    ssi_fcdata_consumer_id: str = ""
    ssi_fcdata_consumer_secret: str = ""
    # SSI v3 auth uses the API key pair. Keep legacy Consumer* fields for
    # compatibility, but allow the issued API secret to be configured
    # separately when SSI provides both profiles.
    ssi_fcdata_api_key: str = ""
    ssi_fcdata_api_secret: str = ""
    ssi_fcdata_public_key: str = ""
    ssi_fcdata_private_key: str = ""
    ssi_api_base_url: str = "https://api.ssi.com.vn"
    ssi_stream_url: str = "wss://stream.ssi.com.vn"
    ssi_api_key_field: str = ""
    ssi_api_secret_field: str = ""
    credential_encryption_key: str = ""

    @field_validator("financial_reports_pdf_cache_dir")
    @classmethod
    def validate_financial_pdf_cache_dir(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("BCTC PDF cache directory must be an absolute path")
        return value

    @field_validator("news_mode", mode="before")
    @classmethod
    def normalize_legacy_news_mode(cls, value: object) -> object:
        # Existing core deployments may still set NEWS_MODE=fixture.
        return "snapshot" if value == "fixture" else value

    # Resolve the repository-local .env instead of depending on the process cwd.
    model_config = SettingsConfigDict(
        env_file=(_PROJECT_ROOT / ".env", _PROJECT_ROOT / "backend" / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def split_csv(value: str) -> list[str]:
    """Return normalized comma-separated settings without accepting wildcards."""
    return [item.strip() for item in value.split(",") if item.strip() and item.strip() != "*"]
