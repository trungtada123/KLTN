"""Document-authorized local Candidate A service, isolated from the v1.1 API.

The pinned service's request, audit and registered-PDF boundaries are reused.
Answers are delegated directly to Candidate A; no QuerySpec or old binder runs.
"""

import asyncio
from collections import deque
from dataclasses import dataclass
import hmac
import json
import math
from pathlib import Path
import re
import time

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator

from finagent_v11.api import (
    AuditSink, IDENTIFIER, LeasedFileResponse, PdfIntegrityError, RequestBoundary,
    credentials_from_environment, verify_registered_pdf,
)
from .reviews import ReviewAccessDenied, ReviewConflict, ReviewError, ReviewNotFound, ReviewStore, _catalog


_FLAGS = {"production_verified": False, "automatic_release_authorized": False,
          "requires_human_review": True, "quality_decision": "NO_GO"}


@dataclass(frozen=True)
class ServicePolicy:
    max_body_bytes: int = 16_384
    max_response_bytes: int = 4_194_304
    max_pdf_bytes: int = 134_217_728
    max_concurrency: int = 1
    rate_per_minute: int = 30
    answer_timeout_seconds: float = 120.0
    queue_timeout_seconds: float = 0.1
    body_timeout_seconds: float = 5.0

    def __post_init__(self):
        limits = {"max_body_bytes": (1024, 65536), "max_response_bytes": (1024, 4194304),
                  "max_pdf_bytes": (1024, 536870912), "max_concurrency": (1, 8),
                  "rate_per_minute": (1, 600)}
        for name, (low, high) in limits.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError("invalid service resource policy")
        for name in ("answer_timeout_seconds", "queue_timeout_seconds", "body_timeout_seconds"):
            value = getattr(self, name)
            upper = 300 if name == "answer_timeout_seconds" else 60
            if type(value) not in (float, int) or not math.isfinite(value) or not 0 < value <= upper:
                raise ValueError("invalid service timeout policy")


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: str = Field(min_length=1, max_length=128, pattern=IDENTIFIER.pattern)
    question: str = Field(min_length=1, max_length=4000)

    @field_validator("question")
    @classmethod
    def safe_question(cls, value):
        if not value.strip() or any(ord(char) < 32 and char not in "\n\t" for char in value):
            raise ValueError("invalid question")
        return value


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: str = Field(min_length=1, max_length=128, pattern=IDENTIFIER.pattern)
    query: str = Field(min_length=1, max_length=4000)
    max_results: int = Field(default=5, ge=1, le=5)

    @field_validator("query")
    @classmethod
    def safe_query(cls, value):
        return AnswerRequest.safe_question(value)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    action: str = Field(pattern=r"^(confirm|reject|request_changes|comment)$")
    comment: str = Field(default="", max_length=4000)
    corrected_text: str | None = Field(default=None, max_length=8000)

    @field_validator("comment", "corrected_text")
    @classmethod
    def safe_text(cls, value):
        if value is not None and any(ord(char) < 32 and char not in "\n\t" for char in value):
            raise ValueError("invalid annotation")
        return value


def create_app(engines: dict, credentials: dict[str, dict], *, audit_path=None,
               policy: ServicePolicy | None = None, review_store: ReviewStore | None = None,
               static_root=None) -> FastAPI:
    """Build a private local app from explicitly registered per-document engines."""
    policy = policy or ServicePolicy()
    if not engines or not credentials or (review_store is not None and not isinstance(review_store, ReviewStore)):
        raise ValueError("explicit pilot service configuration required")
    registered, sources, catalogs, pdfs = dict(engines), {}, {}, {}
    for document_id, engine in registered.items():
        if not isinstance(document_id, str) or not IDENTIFIER.fullmatch(document_id):
            raise ValueError("invalid registered document ID")
        source_id = getattr(engine, "source_document_id", None)
        if not isinstance(source_id, str) or not IDENTIFIER.fullmatch(source_id):
            raise ValueError("registered source identity required")
        if getattr(engine, "top_k", None) != 5:
            raise ValueError("Candidate A requires frozen Top5")
        if not all(callable(getattr(engine, method, None)) for method in (
                "answer", "search", "validate_citation", "validate_search_result")):
            raise ValueError("Candidate A engine contract required")
        catalog = _catalog(getattr(engine, "catalog_identity", None))
        if catalog["source_document_id"] != source_id:
            raise ValueError("source catalog identity mismatch")
        sources[document_id], catalogs[document_id] = source_id, dict(catalog)
        path, digest = getattr(engine, "document_pdf_path", None), getattr(engine, "document_pdf_sha256", None)
        if path is not None or digest is not None:
            if not isinstance(path, (str, Path)) or not isinstance(digest, str):
                raise ValueError("registered PDF requires path and digest together")
            path = Path(path)
            if (not path.is_absolute() or path.suffix.lower() != ".pdf" or path.is_symlink() or
                    path.resolve(strict=False) != path or any(parent.is_symlink() for parent in path.parents) or
                    not re.fullmatch(r"[a-f0-9]{64}", digest)):
                raise ValueError("invalid registered PDF identity")
            pdfs[document_id] = (path, digest)
    principals, owners, source_owners = {}, {}, {}
    for key, configured in credentials.items():
        if (not isinstance(key, str) or not 24 <= len(key) <= 4096 or not key.isascii() or
                any(char.isspace() for char in key)):
            raise ValueError("service credential must be an opaque high-entropy token")
        value = dict(configured)
        if set(value) - {"principal_id", "tenant_id", "document_ids", "roles"}:
            raise ValueError("unexpected principal configuration")
        for name in ("principal_id", "tenant_id"):
            if not isinstance(value.get(name), str) or not IDENTIFIER.fullmatch(value[name]):
                raise ValueError("invalid principal identity")
        documents, roles = value.get("document_ids"), value.get("roles", ["analyst"])
        if not isinstance(documents, list) or not documents or any(item not in registered for item in documents):
            raise ValueError("explicit existing document permissions required")
        if not isinstance(roles, list) or not roles or set(roles) - {"analyst", "reviewer"}:
            raise ValueError("invalid pilot principal roles")
        value["document_ids"], value["roles"] = frozenset(documents), frozenset(roles)
        for document in documents:
            if owners.setdefault(document, value["tenant_id"]) != value["tenant_id"]:
                raise ValueError("cross-tenant document registration prohibited")
            if source_owners.setdefault(sources[document], value["tenant_id"]) != value["tenant_id"]:
                raise ValueError("cross-tenant source document alias prohibited")
        identity = (value["tenant_id"], value["principal_id"])
        if identity in principals and principals[identity] != value:
            raise ValueError("ambiguous principal permissions")
        principals[identity] = value
    key_entries = [(key.encode("ascii"), (value["tenant_id"], value["principal_id"]))
                   for key, value in credentials.items()]
    audit = AuditSink(audit_path)
    slots, inflight = asyncio.Semaphore(policy.max_concurrency), set()
    request_times = {identity: deque() for identity in principals}
    bearer = HTTPBearer(auto_error=False)
    app = FastAPI(title="FinAgent Candidate A internal pilot", version="pilot-a-v1", debug=False,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(RequestBoundary, policy=policy, audit=audit)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({"detail": "INVALID_REQUEST"}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        return JSONResponse({"detail": "SERVICE_UNAVAILABLE"}, status_code=503)

    async def authorize(request: Request, supplied: HTTPAuthorizationCredentials | None = Depends(bearer)):
        selected = None
        token = supplied.credentials.encode("utf-8") if supplied else b""
        if len(token) <= 4096:
            for key, identity in key_entries:
                if hmac.compare_digest(key, token):
                    selected = principals[identity]
        if selected is None:
            raise HTTPException(401, "AUTHENTICATION_REQUIRED", headers={"WWW-Authenticate": "Bearer"})
        request.state.principal_id, request.state.tenant_id = selected["principal_id"], selected["tenant_id"]
        window = request_times[(selected["tenant_id"], selected["principal_id"])]
        now = time.monotonic()
        while window and now - window[0] >= 60:
            window.popleft()
        if len(window) >= policy.rate_per_minute:
            raise HTTPException(429, "RATE_LIMITED", headers={"Retry-After": "60"})
        window.append(now)
        return selected

    def check_document(document_id, request, principal):
        if not IDENTIFIER.fullmatch(document_id) or document_id not in principal["document_ids"]:
            raise HTTPException(403, "DOCUMENT_ACCESS_DENIED")
        request.state.document_id = document_id

    def validate_budget(value):
        if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > policy.max_response_bytes:
            raise ValueError("response budget exceeded")

    async def run_bounded(function, *args, timeout_detail="ANSWER_TIMEOUT", retain_slot=False):
        try:
            await asyncio.wait_for(slots.acquire(), policy.queue_timeout_seconds)
        except (TimeoutError, asyncio.TimeoutError):
            raise HTTPException(503, "CAPACITY_EXHAUSTED", headers={"Retry-After": "1"}) from None
        worker = asyncio.create_task(asyncio.to_thread(function, *args))
        inflight.add(worker)
        lease = {"released": False, "abandoned": False}

        def release_slot():
            if not lease["released"]:
                lease["released"] = True
                slots.release()

        def abandon():
            lease["abandoned"] = True
            if worker.done():
                release_slot()

        def finish(task):
            inflight.discard(task)
            failed = task.cancelled() or task.exception() is not None
            if not retain_slot or lease["abandoned"] or failed:
                release_slot()

        worker.add_done_callback(finish)
        try:
            value = await asyncio.wait_for(asyncio.shield(worker), policy.answer_timeout_seconds)
            return (value, release_slot) if retain_slot else value
        except (TimeoutError, asyncio.TimeoutError):
            # Python cannot kill this thread: capacity stays leased until it really ends.
            abandon()
            raise HTTPException(504, timeout_detail) from None
        except PdfIntegrityError:
            abandon()
            raise HTTPException(409, "DOCUMENT_INTEGRITY_FAILURE") from None
        except ReviewAccessDenied:
            abandon()
            raise HTTPException(403, "REVIEW_ACCESS_DENIED") from None
        except ReviewNotFound:
            abandon()
            raise HTTPException(404, "REVIEW_DRAFT_NOT_FOUND") from None
        except ReviewConflict:
            abandon()
            raise HTTPException(409, "REVIEW_REVISION_CONFLICT") from None
        except ReviewError:
            abandon()
            raise HTTPException(422, "INVALID_REVIEW_ACTION") from None
        except asyncio.CancelledError:
            abandon()
            raise
        except Exception:
            abandon()
            raise HTTPException(503, "SERVICE_UNAVAILABLE") from None

    def asset(name):
        root = Path(static_root).resolve() if static_root is not None else Path(__file__).resolve().parents[2] / "static" / "pilot_a_v1"
        allowed = {"index.html": "text/html", "app.js": "text/javascript", "style.css": "text/css"}
        if name == "vendor/lucide.js":
            root = Path(__file__).resolve().parents[2] / "static"
            allowed[name] = "text/javascript"
        path = root / name
        if (name not in allowed or not path.is_file() or path.is_symlink() or
                not path.resolve().is_relative_to(root.resolve()) or
                any(parent.is_symlink() for parent in path.parents)):
            raise HTTPException(404, "ASSET_NOT_FOUND")
        return FileResponse(path, media_type=allowed[name], headers={
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self' blob:; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})

    @app.get("/", include_in_schema=False)
    async def workbench():
        return asset("index.html")

    @app.get("/static/{name:path}", include_in_schema=False)
    @app.get("/assets/pilot_a_v1/{name:path}", include_in_schema=False)
    async def static_asset(name: str):
        return asset(name)

    @app.get("/assets/vendor/lucide.js", include_in_schema=False)
    async def lucide_asset():
        return asset("vendor/lucide.js")

    @app.get("/health")
    async def health():
        return {"status": "UP", "mode": "INTERNAL_PILOT_A", **_FLAGS}

    @app.get("/v1/session")
    async def session(principal=Depends(authorize)):
        return {"principal_id": principal["principal_id"], "tenant_id": principal["tenant_id"],
                "roles": sorted(principal["roles"]), "document_ids": sorted(principal["document_ids"])}

    @app.get("/v1/documents")
    async def documents(principal=Depends(authorize)):
        return {"documents": [{"document_id": name, "source_document_id": sources[name],
                               "title": getattr(registered[name], "title", name), "top_k": 5,
                               "pdf_available": name in pdfs} for name in sorted(principal["document_ids"])]}

    @app.get("/v1/documents/{document_id}/pdf")
    async def source_pdf(document_id: str, request: Request, principal=Depends(authorize)):
        check_document(document_id, request, principal)
        if document_id not in pdfs:
            raise HTTPException(404, "PDF_NOT_REGISTERED")
        byte_range = request.headers.get("range")
        if byte_range and not re.fullmatch(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)", byte_range):
            raise HTTPException(416, "SINGLE_BYTE_RANGE_REQUIRED")
        path, digest = pdfs[document_id]
        observed, release = await run_bounded(verify_registered_pdf, path, digest, policy.max_pdf_bytes,
                                              timeout_detail="DOCUMENT_VERIFICATION_TIMEOUT", retain_slot=True)
        request.state.outcome = "SOURCE_PDF_VERIFIED"
        try:
            return LeasedFileResponse(path, media_type="application/pdf", filename=document_id + ".pdf",
                                      content_disposition_type="inline", stat_result=observed,
                                      headers={"X-Document-SHA256": digest}, release_slot=release,
                                      stream_timeout_seconds=policy.answer_timeout_seconds)
        except Exception:
            release()
            raise HTTPException(503, "SERVICE_UNAVAILABLE") from None

    def validate_citations(document_id, value, *, bind_input=False):
        citations = value.get("citations", [])
        if not isinstance(citations, list):
            raise ValueError("invalid citations")
        for citation in citations:
            if (not isinstance(citation, dict) or citation.get("source_document_id") != sources[document_id] or
                    registered[document_id].validate_citation(citation) is not True):
                raise ValueError("citation escaped registered source")
            if bind_input:
                catalog = value.get("source_catalog")
                source = catalog.get(citation.get("source_id")) if isinstance(catalog, dict) else None
                if not isinstance(source, dict) or citation.get("quote") != source.get("text"):
                    raise ValueError("citation was not supplied in this request")
                for key in ("source_document_id", "page", "pdf_page", "table_id", "block_id", "row", "col", "cell_id"):
                    if key in source and (type(citation.get(key)) is not type(source[key]) or citation.get(key) != source[key]):
                        raise ValueError("citation input locator mismatch")
        if value.get("status") == "ANSWER_DRAFT" and (
                not citations or value.get("citation_validation", {}).get("valid") is not True):
            raise ValueError("answer draft requires valid source citations")
        return citations

    @app.post("/v1/search")
    async def search(body: SearchRequest, request: Request, principal=Depends(authorize)):
        check_document(body.document_id, request, principal)

        def retrieve():
            result = registered[body.document_id].search(body.query, body.max_results)
            if not isinstance(result, dict):
                raise ValueError("invalid source search")
            if result.get("source_document_id") != sources[body.document_id]:
                raise ValueError("search escaped registered source")
            hits = result.get("results")
            if not isinstance(hits, list) or len(hits) > body.max_results:
                raise ValueError("invalid source search results")
            validator = registered[body.document_id].validate_search_result
            if any(validator(hit) is not True for hit in hits + result.get("top5", [])):
                raise ValueError("search escaped registered catalog")
            validate_citations(body.document_id, result)
            validate_budget(result)
            return result

        result = await run_bounded(retrieve, timeout_detail="SEARCH_TIMEOUT")
        request.state.outcome = "SOURCE_SEARCH_CANDIDATES"
        return {"request_id": request.state.request_id, "document_id": body.document_id,
                "delivery_mode": request.state.outcome, "result": result, **_FLAGS}

    @app.post("/v1/answer")
    async def answer(body: AnswerRequest, request: Request, principal=Depends(authorize)):
        check_document(body.document_id, request, principal)
        if "analyst" not in principal["roles"]:
            raise HTTPException(403, "DRAFT_AUTHOR_ROLE_REQUIRED")

        def answer_and_snapshot():
            # The exact user question reaches Candidate A directly, with no legacy parser.
            result = registered[body.document_id].answer(
                body.question, request_id=request.state.request_id,
                actor={"principal_id": principal["principal_id"], "tenant_id": principal["tenant_id"]})
            if (not isinstance(result, dict) or not isinstance(result.get("status"), str) or
                    result["status"] == "VERIFIED_DRAFT" or
                    not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", result["status"])):
                raise ValueError("invalid Candidate A response")
            for key, expected in _FLAGS.items():
                if key in result and result[key] != expected:
                    raise ValueError("invalid release claim")
            if (result.get("semantic_answer_verified") is True or result.get("human_review_required") is False or
                    result.get("citation_validation", {}).get("semantic_answer_verified") is True):
                raise ValueError("invalid content verification claim")
            validate_citations(body.document_id, result, bind_input=True)
            validate_budget(result)
            response = {"request_id": request.state.request_id, "document_id": body.document_id,
                        "delivery_mode": "ANALYST_REVIEW_REQUIRED", "result": result, **_FLAGS}
            if review_store is not None:
                response["review"] = review_store.save_draft(
                    principal, body.document_id, request.state.request_id, body.question,
                    result, catalogs[body.document_id])
            validate_budget(response)
            return response

        # Persist inside the same worker: a timed-out model response remains auditable.
        response = await run_bounded(answer_and_snapshot)
        request.state.outcome = "ANALYST_REVIEW_REQUIRED"
        return response

    def require_reviews():
        if review_store is None:
            raise HTTPException(404, "REVIEW_STORE_NOT_CONFIGURED")
        return review_store

    @app.get("/v1/reviews")
    @app.get("/v1/drafts")
    async def drafts(request: Request, principal=Depends(authorize)):
        result = await run_bounded(require_reviews().list_drafts, principal, timeout_detail="REVIEW_STORE_TIMEOUT")
        response = {"drafts": result, **_FLAGS}
        validate_budget(response)
        request.state.outcome = "REVIEW_SUMMARIES"
        return response

    @app.get("/v1/reviews/{draft_id}")
    @app.get("/v1/drafts/{draft_id}")
    async def draft(draft_id: str, request: Request, principal=Depends(authorize)):
        result = await run_bounded(require_reviews().get, principal, draft_id, timeout_detail="REVIEW_STORE_TIMEOUT")
        validate_budget(result)
        request.state.document_id = result["snapshot"]["document_id"]
        request.state.outcome = "IMMUTABLE_REVIEW_DRAFT"
        return result

    @app.post("/v1/reviews/{draft_id}/events")
    @app.post("/v1/drafts/{draft_id}/events")
    async def review_event(draft_id: str, body: ReviewRequest, request: Request, principal=Depends(authorize)):
        target = require_reviews()
        if "reviewer" not in principal["roles"]:
            raise HTTPException(403, "EXPLICIT_REVIEWER_REQUIRED")

        def append():
            detail = target.get(principal, draft_id)
            result = target.review(principal, draft_id, expected_revision=body.expected_revision,
                                   action=body.action, comment=body.comment, corrected_text=body.corrected_text)
            return detail["snapshot"]["document_id"], result

        document_id, result = await run_bounded(append, timeout_detail="REVIEW_STORE_TIMEOUT")
        validate_budget(result)
        request.state.document_id, request.state.outcome = document_id, "HUMAN_REVIEW_EVENT_RECORDED"
        return result

    return app
