from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.v1 import credentials, health, market
from app.core.config import Settings


def test_fcdata_v2_accepts_official_consumer_pair_without_trading_keys(monkeypatch):
    settings = Settings(
        _env_file=None,
        ssi_fcdata_protocol="v2",
        ssi_fcdata_consumer_id="consumer",
        ssi_fcdata_consumer_secret="secret",
    )
    for name in (
        "SSI_FCDATA_CONSUMER_ID",
        "SSI_FCDATA_CONSUMER_SECRET",
        "SSI_FCDATA_PUBLIC_KEY",
        "SSI_FCDATA_PRIVATE_KEY",
        "SSI_FCDATA_API_KEY",
        "SSI_FCDATA_API_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(credentials, "Settings", lambda: settings)
    profile = credentials._global_fcdata_credentials()
    assert profile.consumer_id == "consumer"
    assert profile.public_key == profile.private_key == ""


def test_live_mode_from_dotenv_refuses_fixture_without_process_override(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_MODE", raising=False)
    monkeypatch.setattr(market, "get_settings", lambda: SimpleNamespace(market_data_mode="live"))
    monkeypatch.setattr(market, "provider", SimpleNamespace(provider_name="fixture"))
    with pytest.raises(HTTPException) as error:
        market._ensure_market_provider()
    assert error.value.status_code == 503
    assert "refusing fixture fallback" in error.value.detail


def test_live_readiness_is_not_fixture_ready_without_credentials(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_MODE", raising=False)
    monkeypatch.setattr(
        health,
        "get_settings",
        lambda: SimpleNamespace(market_data_mode="live", ssi_live_enabled=True),
    )
    monkeypatch.setattr(credentials, "_global_fcdata_credentials", lambda: None)
    with pytest.raises(HTTPException) as error:
        health.ready()
    assert error.value.status_code == 503
    assert "fixture fallback is disabled" in error.value.detail


@pytest.mark.parametrize("private_key", ["", "signing-key"])
def test_v3_api_pair_needs_no_consumer_or_public_keys(monkeypatch, private_key):
    settings = Settings(
        _env_file=None,
        ssi_fcdata_protocol="v3",
        ssi_fcdata_api_key="issued-api-key",
        ssi_fcdata_api_secret="issued-api-secret",
        ssi_fcdata_private_key=private_key,
    )
    for name in (
        "SSI_FCDATA_CONSUMER_ID", "SSI_FCDATA_CONSUMER_SECRET",
        "SSI_FCDATA_PUBLIC_KEY", "SSI_FCDATA_PRIVATE_KEY",
        "SSI_FCDATA_API_KEY", "SSI_FCDATA_API_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(credentials, "Settings", lambda: settings)
    profile = credentials._global_fcdata_credentials()
    assert profile is not None
    assert profile.api_key == "issued-api-key"
    assert profile.api_secret == "issued-api-secret"
    assert profile.consumer_id == profile.consumer_secret == profile.public_key == ""
    assert profile.private_key == private_key
    assert credentials._ssi_mapping().token_payload(profile) == {
        "apiKey": "issued-api-key", "apiSecret": "issued-api-secret",
    }
    trading = credentials._system_trading_credentials()
    assert trading is not None
    assert trading.consumer_id == ""
    assert trading.api_key == profile.api_key


def test_partial_v3_pair_does_not_mix_with_legacy_secret(monkeypatch):
    from app.contexts.market.infrastructure.ssi_client import SsiContractError

    monkeypatch.setenv("SSI_FCDATA_API_KEY", "api-key")
    monkeypatch.setenv("SSI_FCDATA_API_SECRET", "")
    monkeypatch.setenv("SSI_FCDATA_CONSUMER_ID", "legacy-id")
    monkeypatch.setenv("SSI_FCDATA_CONSUMER_SECRET", "legacy-secret")
    monkeypatch.setattr(credentials, "Settings", lambda: Settings(_env_file=None, ssi_fcdata_protocol="v3"))
    with pytest.raises(SsiContractError, match="incomplete"):
        credentials._global_fcdata_credentials()


def test_v3_request_does_not_invent_consumer_id_from_api_key():
    profile = credentials.CredentialRequest(api_key="api-key", api_secret="api-secret").to_credentials()
    assert profile.api_key == "api-key"
    assert profile.consumer_id == profile.consumer_secret == profile.public_key == ""


@pytest.mark.asyncio
async def test_v3_fcdata_session_uses_only_api_pair_and_keeps_token_server_side(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from cryptography.fernet import Fernet
    from app.contexts.identity.application.credential_vault import CredentialCipher, InMemoryCredentialVault, ProviderService, SsiCredentials

    profile = SsiCredentials("", "", "", "optional-signing-key", "api-key", "api-secret")
    monkeypatch.setattr(credentials, "get_settings", lambda: SimpleNamespace(ssi_live_enabled=True, ssi_fcdata_protocol="v3"))
    monkeypatch.setattr(credentials, "_global_fcdata_credentials", lambda: profile)
    expiry = datetime.now(UTC) + timedelta(hours=1)

    class VerifiedAuth:
        async def issue_token(self, configured, *, mapping):
            assert mapping.token_payload(configured) == {"apiKey": "api-key", "apiSecret": "api-secret"}
            return {"accessToken": "server-only-token", "expiresAt": int(expiry.timestamp() * 1000)}

    monkeypatch.setattr(credentials, "SsiAuthClient", VerifiedAuth)
    vault = InMemoryCredentialVault(CredentialCipher(Fernet.generate_key().decode()))
    response = await credentials.start_fcdata_session(vault, x_user_id="demo-user")
    assert response.status == "authenticated"
    assert "server-only-token" not in response.model_dump_json()
    assert vault.access_token(response.session_id, "demo-user", ProviderService.FCDATA) == "server-only-token"
