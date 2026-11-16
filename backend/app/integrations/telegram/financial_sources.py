"""Financial source references from the shared, owner-scoped query result."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from uuid import UUID

import httpx

from .backend_client import BackendQueryError, _conversation_headers

_IDENTITY = re.compile(r"[A-Za-z0-9_-]{1,128}")


def financial_turns(result: dict) -> list[dict]:
    sections = [result, *(result.get("sections") or [])]
    turns, seen = [], set()
    for section in sections:
        if not isinstance(section, dict):
            continue
        for turn in [section.get("financial"), *(section.get("source_turns") or [])]:
            if not isinstance(turn, dict):
                continue
            identity = turn.get("turn_id")
            if (
                isinstance(identity, str) and _IDENTITY.fullmatch(identity)
                and type(turn.get("revision")) is int and turn["revision"] > 0
                and identity not in seen
                and (turn.get("citations") or turn.get("candidate_sources"))
            ):
                turns.append(turn)
                seen.add(identity)
    return turns


async def fetch_pdf(client: httpx.AsyncClient, api_root: str, source: dict) -> bytes:
    turn = source.get("turn_id")
    conversation = source.get("conversation_id")
    if not isinstance(turn, str) or not _IDENTITY.fullmatch(turn):
        raise BackendQueryError("invalid_pdf_reference")
    try:
        conversation = str(UUID(conversation))
    except (ValueError, TypeError, AttributeError) as exc:
        raise BackendQueryError("invalid_pdf_reference") from exc
    response = await client.get(
        api_root + f"/api/v1/financial-reports/questions/{turn}/pdf",
        params={"conversation_id": conversation, "revision": source["revision"]},
        headers=_conversation_headers(source["capability"]),
        timeout=30,
    )
    response.raise_for_status()
    data = response.content
    if not data.startswith(b"%PDF-") or len(data) > 45 * 1024 * 1024:
        raise BackendQueryError("invalid_pdf")
    expected = source.get("document_sha256")
    if expected and hashlib.sha256(data).hexdigest() != expected:
        raise BackendQueryError("pdf_hash_mismatch")
    return data


def source_description(turn: dict[str, Any], section: dict) -> str:
    proof = section.get("verified_numeric") or {}
    title = proof.get("report_title") or turn.get("report_title") or "Báo cáo tài chính"
    references = turn.get("citations") or turn.get("candidate_sources", [])
    pages = sorted({row["page"] for row in references
                    if isinstance(row, dict) and type(row.get("page")) is int})
    return f"{title} · Trang {', '.join(map(str, pages))}"
