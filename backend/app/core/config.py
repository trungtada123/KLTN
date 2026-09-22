from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    app_name: str = "finagent"
    app_env: str = "development"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    database_url: str = "postgresql+psycopg://finagent:finagent@localhost:5432/finagent"
    valkey_url: str = "redis://localhost:6379/0"
    qdrant_url: str = "http://localhost:6333"
    minio_endpoint: str = "localhost:9000"
    minio_bucket: str = "finagent"
    frontend_origin: str = "http://localhost:5173"
    # Comma-separated browser origins/hosts. Keep production values explicit;
    # do not use wildcard CORS or wildcard trusted hosts.
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,https://app.trungai.io.vn"
    allowed_hosts: str = "localhost,127.0.0.1,app.trungai.io.vn,testserver"
    llm_enabled: bool = False
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_requests_per_minute: int = 15
    gemini_requests_per_day: int = 500
    telegram_enabled: bool = False
    ssi_live_enabled: bool = False
    ssi_fcdata_consumer_id: str = ""
    ssi_fcdata_consumer_secret: str = ""
    # SSI v3 auth uses the API key pair. Keep legacy Consumer* fields for
    # compatibility, but allow the issued API secret to be configured
    # separately when SSI provides both profiles.
    ssi_fcdata_api_key: str = ""
    ssi_fcdata_api_secret: str = ""
    ssi_fcdata_public_key: str = ""
    ssi_fcdata_private_key: str = ""
    ssi_stream_url: str = "wss://stream.ssi.com.vn"
    ssi_api_key_field: str = ""
    ssi_api_secret_field: str = ""
    credential_encryption_key: str = ""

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
