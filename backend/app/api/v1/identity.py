from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.v1.credentials import Vault, request_vault
from app.contexts.identity.application.credential_vault import ProviderService
from app.core.session_identity import (
    SESSION_COOKIE,
    identity_payload,
    open_identity,
    private_response_headers,
    read_identity,
    revoke_identity,
)

router = APIRouter(prefix="/identity", tags=["private-session"])


@router.post("/session")
def start_session(request: Request, response: Response) -> dict[str, str]:
    private_response_headers(response)
    return identity_payload(open_identity(request, response))


@router.get("/session")
def current_session(request: Request, response: Response) -> dict[str, str]:
    private_response_headers(response)
    identity = read_identity(request)
    if identity is None:
        raise HTTPException(status_code=401, detail="Open a private Astro Fi session first")
    return identity_payload(identity)


@router.delete("/session", status_code=204)
def end_session(request: Request, vault: Annotated[Vault, Depends(request_vault)]) -> Response:
    identity = revoke_identity(request)
    if identity is not None:
        vault.revoke(identity.actor_id, ProviderService.TRADING)
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/api/v1", httponly=True, samesite="lax")
    private_response_headers(response)
    return response
