"""Financial source references from the shared, owner-scoped query result."""

from __future__ import annotations

import hashlib
import re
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
                and (identity, turn["revision"]) not in seen
                and (turn.get("citations") or turn.get("candidate_sources"))
            ):
                turns.append(turn)
                seen.add((identity, turn["revision"]))
    return turns


def source_groups(result: dict) -> list[dict]:
    """Keep each document/page together, including operands from separate turns."""
    groups = {}
    sections = [result, *(result.get("sections") or [])]
    for turn in financial_turns(result):
        citations = turn.get("citations") or []
        if not citations and not turn.get("candidate_pdf_available"):
            continue
        related = not bool(citations)
        section = next(
            (item for item in sections if isinstance(item, dict)
             and (item.get("financial") or {}).get("turn_id") == turn["turn_id"]),
            {},
        )
        proof = section.get("verified_numeric") or {}
        title = proof.get("report_title") or turn.get("report_title") or "Báo cáo tài chính"
        for citation in citations or turn.get("candidate_sources", []):
            if not isinstance(citation, dict):
                continue
            identity, page = citation.get("source_id"), citation.get("page")
            if (not isinstance(identity, str) or not _IDENTITY.fullmatch(identity)
                    or type(page) is not int or page < 1):
                continue
            document = turn.get("document_id") or turn["turn_id"]
            digest = turn.get("document_sha256")
            group = groups.setdefault((document, digest, page, related), {
                "turn_id": turn["turn_id"], "revision": turn["revision"],
                "document_sha256": digest, "page": page, "related": related,
                "title": title, "description": f"{title} · Trang {page}", "references": [],
            })
            reference = {
                "turn_id": turn["turn_id"], "revision": turn["revision"],
                "source_id": identity, "page": page,
            }
            if reference not in group["references"]:
                group["references"].append(reference)
    return list(groups.values())


def _source_context(source: dict) -> str:
    try:
        return str(UUID(source["conversation_id"]))
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise BackendQueryError("invalid_pdf_reference") from exc


async def fetch_preview(
    client: httpx.AsyncClient, api_root: str, source: dict, reference: dict,
) -> dict:
    conversation = _source_context(source)
    turn, identity = reference.get("turn_id"), reference.get("source_id")
    if any(not isinstance(value, str) or not _IDENTITY.fullmatch(value)
           for value in (turn, identity)):
        raise BackendQueryError("invalid_pdf_reference")
    response = await client.get(
        api_root + f"/api/v1/financial-reports/questions/{turn}/sources/{identity}",
        params={"conversation_id": conversation, "revision": reference["revision"]},
        headers=_conversation_headers(source["capability"]), timeout=30,
    )
    response.raise_for_status()
    try:
        result = response.json()
    except ValueError as exc:
        raise BackendQueryError("invalid_source_preview") from exc
    if (not isinstance(result, dict) or type(result.get("page")) is not int
            or result["page"] != reference.get("page")):
        raise BackendQueryError("invalid_source_preview")
    return result


async def upgrade_legacy_source(client: httpx.AsyncClient, api_root: str, source: dict) -> dict:
    """Old PDF buttons also open the cited page using the saved owned answer."""
    if source.get("references"):
        return source
    conversation = _source_context(source)
    response = await client.get(
        api_root + f"/api/v1/conversations/{conversation}",
        headers=_conversation_headers(source["capability"]), timeout=15,
    )
    response.raise_for_status()
    try:
        turns = response.json().get("turns", [])
    except (ValueError, AttributeError) as exc:
        raise BackendQueryError("invalid_source_preview") from exc
    for saved in turns:
        answer = (saved.get("response") if isinstance(saved, dict) else None) or {}
        for group in source_groups(answer):
            if any(
                (ref["turn_id"], ref["revision"]) == (source["turn_id"], source["revision"])
                for ref in group["references"]
            ):
                return {**source, **group}
    raise BackendQueryError("source_preview_unavailable")


async def fetch_pdf(client: httpx.AsyncClient, api_root: str, source: dict) -> bytes:
    turn = source.get("turn_id")
    if not isinstance(turn, str) or not _IDENTITY.fullmatch(turn):
        raise BackendQueryError("invalid_pdf_reference")
    response = await client.get(
        api_root + f"/api/v1/financial-reports/questions/{turn}/pdf",
        params={"conversation_id": _source_context(source), "revision": source["revision"]},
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
