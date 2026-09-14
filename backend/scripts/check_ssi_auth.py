"""Safely smoke-test the configured SSI v3 Market token.

The script never prints keys, request bodies, access tokens, or response bodies
except for the provider's numeric error code and a short, scrubbed message.
Run from ``backend`` with the repository ``.env`` present.
"""

from __future__ import annotations

import asyncio
import re

import httpx
from app.contexts.identity.application.credential_vault import SsiCredentials
from app.contexts.market.infrastructure.ssi_client import (
    SsiApiCredentialMapping,
    SsiAuthClient,
)
from app.core.config import get_settings


def _message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return "non-JSON response"
    if not isinstance(payload, dict):
        return "invalid response shape"
    code = payload.get("code")
    message = payload.get("msg") or payload.get("message") or "provider error"
    if not isinstance(message, str):
        message = "provider error"
    message = re.sub(r"[\r\n\t]+", " ", message).strip()[:180]
    message = message.encode("ascii", "replace").decode("ascii")
    return f"code={code!s} message={message}"


async def main() -> int:
    settings = get_settings()
    api_key = settings.ssi_fcdata_api_key or settings.ssi_fcdata_consumer_id
    api_secret = settings.ssi_fcdata_api_secret or settings.ssi_fcdata_consumer_secret
    required = (
        api_key,
        api_secret,
        settings.ssi_fcdata_public_key,
        settings.ssi_fcdata_private_key,
    )
    if not all(required):
        print("SSI credential configuration is incomplete")
        return 2
    credentials = SsiCredentials(
        settings.ssi_fcdata_consumer_id,
        settings.ssi_fcdata_consumer_secret,
        settings.ssi_fcdata_public_key,
        settings.ssi_fcdata_private_key,
        api_key=api_key,
        api_secret=api_secret,
    )
    try:
        payload = await SsiAuthClient().issue_token(
            credentials, mapping=SsiApiCredentialMapping.documented_contract()
        )
    except httpx.HTTPStatusError as exc:
        print(f"SSI auth failed: HTTP {exc.response.status_code} {_message(exc.response)}")
        return 1
    except Exception as exc:
        print(f"SSI auth failed: {type(exc).__name__}")
        return 1
    fields = ", ".join(sorted(payload)) if isinstance(payload, dict) else "unknown"
    print(f"SSI auth succeeded; response fields: {fields}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
