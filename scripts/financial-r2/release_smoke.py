"""Run the serving gate against the actual financial Chat and PDF endpoints."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

import httpx
from releases import document_pins, read_json

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_BOX = ("x", "y", "w", "h")
_MAX_TRACE_TAIL = 2 * 1024 * 1024
_CASES = {
    "document_id",
    "question",
    "source_id",
    "page",
    "source_box",
    "answer_contains",
    "source_contains",
}


def _check_box(box: object) -> None:
    if (
        not isinstance(box, dict)
        or set(box) != set(_BOX)
        or any(
            type(box[key]) not in (float, int) or not math.isfinite(box[key])
            for key in _BOX
        )
        or min(box["x"], box["y"]) < 0
        or min(box["w"], box["h"]) <= 0
        or box["x"] + box["w"] > 1.0001
        or box["y"] + box["h"] > 1.0001
    ):
        raise ValueError("Invalid normalized financial smoke bounding box")


def _profile(
    path: Path, release: dict, *, allow_shadow_outage: bool
) -> tuple[dict, str]:
    case = read_json(path)
    fields = {"schema_version", "exact", "narrative", "trace_path"}
    if (
        set(case) - (fields | {"trace_expectation", "channel"})
        or not fields <= case.keys()
    ):
        raise ValueError("Invalid financial release smoke profile fields")
    if case.get("channel", "chat") not in {"chat", "financial_api"}:
        raise ValueError("Invalid financial release smoke channel")
    if type(case["schema_version"]) is not int or case["schema_version"] != 1:
        raise ValueError("Unsupported financial release smoke profile schema")
    for kind in ("exact", "narrative"):
        target = case[kind]
        fields = _CASES | ({"exact"} if kind == "exact" else set())
        if not isinstance(target, dict) or set(target) != fields:
            raise ValueError(f"Invalid financial {kind} smoke case fields")
        if any(
            not isinstance(target[key], str) or not _ID.fullmatch(target[key])
            for key in ("document_id", "source_id")
        ):
            raise ValueError(f"Invalid financial {kind} smoke scope or source")
        if type(target["page"]) is not int or not 1 <= target["page"] <= 10_000:
            raise ValueError(f"Invalid financial {kind} smoke page")
        if any(
            not isinstance(target[key], str) or not 0 < len(target[key].strip()) <= 4000
            for key in ("question", "answer_contains", "source_contains")
        ):
            raise ValueError(f"Invalid financial {kind} smoke question or assertion")
        _check_box(target["source_box"])
    numeric = case["exact"]["exact"]
    if (
        not isinstance(numeric, dict)
        or set(numeric) != {"value", "unit"}
        or not isinstance(numeric["value"], str)
        or not re.fullmatch(r"-?\d+(?:\.\d+)?", numeric["value"])
        or not isinstance(numeric["unit"], str)
        or not 0 < len(numeric["unit"].strip()) <= 40
    ):
        raise ValueError("Invalid financial smoke numeric value or unit")
    if (
        not isinstance(case["trace_path"], str)
        or not Path(case["trace_path"]).is_absolute()
    ):
        raise ValueError("Financial smoke trace path must be absolute")
    serving = release.get("serving", {})
    if serving.get("vector_backend", "faiss") != "faiss":
        raise ValueError(
            "This financial serving gate supports FAISS with optional Qdrant shadow"
        )
    expected = "shadow" if serving.get("shadow_backend") == "qdrant" else "faiss"
    mode = case.get("trace_expectation", expected)
    if mode != expected and not (
        mode == "outage" and expected == "shadow" and allow_shadow_outage
    ):
        raise ValueError(
            "Financial smoke trace expectation does not match the serving identity"
        )
    return case, mode


def _conversation(client: httpx.Client) -> str:
    response = client.post("conversations", json={})
    response.raise_for_status()
    return str(UUID(response.json()["id"]))


def _chat_result(client: httpx.Client, conversation: str, question: str) -> dict:
    with client.stream(
        "POST",
        "query/stream",
        json={
            "question": question,
            "channel": "web",
            "conversation_id": conversation,
            "options": {"financial_new_question": True},
        },
    ) as response:
        response.raise_for_status()
        event = ""
        for line in response.iter_lines():
            if not line:
                event = ""
            elif line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: ") and event in {"result", "error"}:
                if event == "error":
                    raise ValueError(
                        "Financial serving smoke returned a Chat stream error"
                    )
                return json.loads(line[6:])
    raise ValueError("Financial serving smoke did not receive a Chat result")


def reopen_source(client: httpx.Client, proof: dict) -> dict:
    """Reopen one conversation-owned source with the caller's private HTTP session."""
    for key in ("turn_id", "source_id"):
        if not isinstance(proof[key], str) or not _ID.fullmatch(proof[key]):
            raise ValueError("Invalid financial smoke turn or source id")
    base = f"financial-reports/questions/{proof['turn_id']}"
    params = (
        {"conversation_id": proof["conversation_id"], "revision": proof["revision"]}
        if proof["conversation_id"]
        else {}
    )
    response = client.get(f"{base}/sources/{proof['source_id']}", params=params)
    response.raise_for_status()
    preview = response.json()
    png = base64.b64decode(preview.get("png_base64", ""), validate=True)
    expected = proof["source_box"]
    if (
        preview.get("page") != proof["page"]
        or not png.startswith(b"\x89PNG\r\n\x1a\n")
        or not any(
            all(abs(actual.get(key, -10) - expected[key]) < 0.0001 for key in _BOX)
            for actual in preview.get("boxes", ())
        )
    ):
        raise ValueError(
            "Financial smoke checked PDF preview has a different page or bounding box"
        )
    digest = hashlib.sha256()
    with client.stream("GET", f"{base}/pdf", params=params) as response:
        response.raise_for_status()
        if (
            response.headers.get("content-type", "").partition(";")[0]
            != "application/pdf"
        ):
            raise ValueError("Financial smoke source did not return a PDF")
        for chunk in response.iter_bytes():
            digest.update(chunk)
    if digest.hexdigest() != proof["pdf_sha256"]:
        raise ValueError("Financial smoke returned different PDF bytes")
    return {
        "page": preview["page"],
        "source_box": expected,
        "pdf_sha256": digest.hexdigest(),
        "preview_sha256": hashlib.sha256(png).hexdigest(),
    }


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _index_proof(release: dict, case: dict, pdf_sha256: str) -> None:
    """The dedicated route projects citations from ExactLookup without Chat's numeric proof."""
    path = Path(release["exact_index"])
    with path.open("rb") as stream:
        if (
            hashlib.file_digest(stream, "sha256").hexdigest()
            != release["exact_index_sha256"]
        ):
            raise ValueError("Financial smoke exact index changed")
    entry = read_json(path)["documents"][case["document_id"]]
    candidates = [
        row
        for field in ("rows", "duration_rows")
        for row in entry.get(field, ())
        if row.get("source_id") == case["source_id"]
        and row.get("page") == case["page"]
        and row.get("unit") == case["exact"]["unit"]
    ]
    if entry.get("sha256") != pdf_sha256 or len(candidates) != 1:
        raise ValueError("Financial smoke source is absent from the pinned exact index")
    row = candidates[0]
    box = row["box"]
    pinned = {
        "x": box["xmin"],
        "y": box["ymin"],
        "w": box["xmax"] - box["xmin"],
        "h": box["ymax"] - box["ymin"],
    }
    if any(abs(pinned[key] - case["source_box"][key]) >= 0.0001 for key in _BOX):
        raise ValueError(
            "Financial smoke bounding box differs from the pinned exact index"
        )
    quote = _fold(row["quote"])
    if quote != _fold(case["source_contains"]):
        raise ValueError("Financial smoke quote differs from the pinned exact index")
    text = quote.replace("−", "-")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    for separator in (".", ","):
        if re.fullmatch(r"-?\d{1,3}(?:" + re.escape(separator) + r"\d{3})+", text):
            text = text.replace(separator, "")
            break
    try:
        if Decimal(text) != Decimal(case["exact"]["value"]):
            raise ValueError(
                "Financial smoke amount differs from the pinned exact index"
            )
    except InvalidOperation as error:
        raise ValueError("Financial smoke expected numeric quote") from error


def _verify_case(
    client: httpx.Client, case: dict, pdf_sha256: str, *, channel: str, release: dict
) -> dict:
    conversation_id = _conversation(client)
    if channel == "financial_api":
        response = client.post(
            "financial-reports/questions",
            json={
                "document_id": case["document_id"],
                "question": case["question"],
                "conversation_id": conversation_id,
            },
        )
        response.raise_for_status()
        turn = response.json()
        visible = turn.get("answer", "")
        if case.get("exact"):
            _index_proof(release, case, pdf_sha256)
    else:
        result = _chat_result(client, conversation_id, case["question"])
        sections = [
            section
            for section in result.get("sections", [])
            if section.get("service") == "financial"
        ]
        if len(sections) != 1 or sections[0].get("status") != "complete":
            raise ValueError(
                "Financial serving smoke requires one complete financial section"
            )
        section = sections[0]
        turn = section.get("financial") or {}
        visible = result.get("answer", "")
        verified = section.get("verified_numeric") or {}
    if turn.get("document_id") != case["document_id"] or turn.get("status") not in {
        "draft",
        "complete",
    }:
        raise ValueError(
            "Financial serving smoke used a different or incomplete financial turn"
        )
    if _fold(case["answer_contains"]) not in _fold(visible):
        raise ValueError(
            "Financial serving smoke answer does not contain the expected fact"
        )
    if channel == "chat" and (exact := case.get("exact")):
        expected = {
            **exact,
            "kind": "pinned_exact_cell",
            "document_id": case["document_id"],
            "document_sha256": pdf_sha256,
            "source_id": case["source_id"],
            "page": case["page"],
        }
        if any(verified.get(key) != value for key, value in expected.items()):
            raise ValueError(
                "Financial serving smoke returned a different pinned numeric proof"
            )
    source = next(
        (
            row
            for row in turn.get("citations", ())
            if row.get("source_id") == case["source_id"]
            and row.get("page") == case["page"]
        ),
        None,
    )
    if not source or _fold(case["source_contains"]) not in _fold(
        source.get("quote", "")
    ):
        raise ValueError("Financial serving smoke returned a different PDF citation")
    if (
        case.get("exact")
        and channel == "financial_api"
        and _fold(source["quote"]) != _fold(case["source_contains"])
    ):
        raise ValueError(
            "Financial smoke numeric citation differs from the pinned exact quote"
        )
    revision = turn.get("revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("Financial serving smoke returned an invalid source revision")
    proof = {
        key: case[key] for key in ("document_id", "page", "source_id", "source_box")
    }
    proof.update(
        pdf_sha256=pdf_sha256,
        conversation_id=conversation_id,
        turn_id=turn["turn_id"],
        revision=revision,
    )
    return {
        **proof,
        **reopen_source(client, proof),
        "exact": case.get("exact"),
        "r2_trace_id": (turn.get("request_context") or {}).get("r2_trace_id"),
    }


def _trace_boundary(path: Path) -> tuple[int, int, int] | None:
    try:
        current = path.stat()
    except FileNotFoundError:
        return None
    return current.st_dev, current.st_ino, current.st_size


def _filtered_trace(
    path: Path, boundary, release: dict, proof: dict, mode: str
) -> dict:
    correlation = proof["r2_trace_id"]
    if not isinstance(correlation, str) or not re.fullmatch(
        r"[0-9a-f]{32}", correlation
    ):
        raise ValueError(
            "Financial narrative did not return an R2 trace correlation id"
        )
    with path.open("rb") as stream:
        if boundary is not None:
            stat = os.fstat(stream.fileno())
            device, inode, offset = boundary
            if (device, inode) != (stat.st_dev, stat.st_ino) or stat.st_size < offset:
                raise ValueError(
                    "Financial smoke trace rotated while the narrative was running"
                )
            stream.seek(offset)
        records = stream.read(_MAX_TRACE_TAIL + 1)
    if len(records) > _MAX_TRACE_TAIL:
        raise ValueError("Financial serving smoke trace window exceeds limit")
    matches = [
        row
        for line in records.splitlines()
        if (row := json.loads(line)).get("trace_id") == correlation
    ]
    if len(matches) != 1:
        raise ValueError("Financial serving smoke did not find a single fresh R2 trace")
    row = matches[0]
    serving = release.get("serving", {})
    expected = {
        "schema_version": 1,
        "stage": "R2_before_flow_statement_overlay",
        "release_sha256": release["source_manifest_sha256"],
        "document_id": proof["document_id"],
        "pdf_sha256": proof["pdf_sha256"],
        "rrf_backend": "faiss",
        "requested_backend": "faiss" if mode == "faiss" else "qdrant_shadow",
        "collection": serving.get("vector_collection"),
        "inventory_sha256": serving.get("vector_manifest_sha256"),
    }
    if any(row.get(key) != value for key, value in expected.items()):
        raise ValueError(
            "Financial R2 trace does not match the expected serving identity"
        )
    called, searched = row.get("qdrant_called"), row.get("qdrant_search_called")
    fallback = row.get("fallback_reason")
    if mode == "shadow" and (
        called is not True
        or searched is not True
        or not row.get("qdrant_top21")
        or fallback
        not in {
            None,
            "tie_internal",
            "tie_boundary",
            "near_tie_internal",
            "near_tie_boundary",
        }
    ):
        raise ValueError("Financial Qdrant shadow comparison did not complete")
    if mode == "outage" and (
        called is not True or fallback not in {"qdrant_unreachable", "qdrant_timeout"}
    ):
        raise ValueError("Financial smoke did not confirm an actual Qdrant outage")
    if mode == "faiss" and (
        called is not False or searched is not False or fallback is not None
    ):
        raise ValueError("Unexpected Qdrant call in FAISS-only financial smoke")
    return {
        **expected,
        "trace_id": correlation,
        "qdrant_called": called,
        "qdrant_search_called": searched,
        "fallback_reason": fallback,
    }


def run_release_smoke(
    release: dict,
    *,
    base_url: str,
    case_path: Path,
    conversation_key: str | None = None,
    allow_shadow_outage: bool = False,
) -> dict:
    profile, mode = _profile(
        case_path, release, allow_shadow_outage=allow_shadow_outage
    )
    pins = document_pins(release)
    trace_path = Path(profile["trace_path"])
    channel = profile.get("channel", "chat")
    headers = {"X-Conversation-Key": conversation_key or secrets.token_urlsafe(32)}
    with httpx.Client(
        base_url=base_url, headers=headers, timeout=180, trust_env=False
    ) as client:
        exact = _verify_case(
            client,
            profile["exact"],
            pins[profile["exact"]["document_id"]],
            channel=channel,
            release=release,
        )
        trace_offset = _trace_boundary(trace_path)
        narrative = _verify_case(
            client,
            profile["narrative"],
            pins[profile["narrative"]["document_id"]],
            channel=channel,
            release=release,
        )
    trace = _filtered_trace(trace_path, trace_offset, release, narrative, mode)
    serving_id = (release.get("serving") or {}).get("serving_sha256")
    return {
        "schema_version": 1,
        "status": "passed",
        "serving_sha256": serving_id,
        "exact": exact,
        "narrative": narrative,
        "vector_trace": trace,
        "channel": channel,
    }
