"""Bounded, document-authorized shadow serving; no ingestion or model calls."""

import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import stat
import threading
import time
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .engine import Copilot
from .models import OperandSpec, QuerySpec
from .query import parse_question
from .reviews import ReviewAccessDenied, ReviewConflict, ReviewError, ReviewNotFound, ReviewStore

IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


@dataclass(frozen=True)
class ServicePolicy:
    max_body_bytes: int = 16_384
    max_response_bytes: int = 1_048_576
    max_pdf_bytes: int = 134_217_728
    max_concurrency: int = 2
    rate_per_minute: int = 30
    answer_timeout_seconds: float = 10.0
    queue_timeout_seconds: float = 0.1
    body_timeout_seconds: float = 5.0

    def __post_init__(self):
        limits = {"max_body_bytes": (1024, 65536), "max_response_bytes": (1024, 4194304),
                  "max_pdf_bytes": (1024, 536870912),
                  "max_concurrency": (1, 8), "rate_per_minute": (1, 600)}
        for name, (low, high) in limits.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError("invalid service resource policy")
        for name in ("answer_timeout_seconds", "queue_timeout_seconds", "body_timeout_seconds"):
            value = getattr(self, name)
            if type(value) not in (float, int) or not math.isfinite(value) or not 0 < value <= 60:
                raise ValueError("invalid service timeout policy")


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: str = Field(min_length=1, max_length=128, pattern=IDENTIFIER.pattern)
    question: str = Field(min_length=1, max_length=4000)
    query_spec: dict | None = None

    @field_validator("question")
    @classmethod
    def safe_question(cls, value):
        if not value.strip() or any(ord(c) < 32 and c not in "\n\t" for c in value):
            raise ValueError("invalid question")
        return value


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: str = Field(min_length=1, max_length=128, pattern=IDENTIFIER.pattern)
    query: str = Field(min_length=1, max_length=4000)
    max_results: int = Field(default=10, ge=1, le=20)

    @field_validator("query")
    @classmethod
    def safe_query(cls, value):
        return AnswerRequest.safe_question(value)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    action: str = Field(pattern=r"^(accept|reject|comment)$")
    comment: str = Field(default="", max_length=4000)

    @field_validator("comment")
    @classmethod
    def safe_comment(cls, value):
        if any(ord(char) < 32 and char not in "\n\t" for char in value):
            raise ValueError("invalid review comment")
        return value


class PdfIntegrityError(ValueError):
    pass


def verify_registered_pdf(path, expected_sha256, max_bytes):
    """Verify an administrator-registered source; callers never supply its path."""
    try:
        if path.is_symlink() or path.resolve(strict=True) != path:
            raise PdfIntegrityError("registered source changed")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= max_bytes:
                raise PdfIntegrityError("invalid registered source size/type")
            first = stream.read(65536)
            if not first.startswith(b"%PDF-"):
                raise PdfIntegrityError("registered source is not PDF")
            digest, size = hashlib.sha256(first), len(first)
            while chunk := stream.read(65536):
                size += len(chunk)
                if size > max_bytes:
                    raise PdfIntegrityError("registered source exceeds resource bound")
                digest.update(chunk)
            after = os.fstat(stream.fileno())
        observed = path.stat(follow_symlinks=False)
        signature = lambda value: (value.st_dev, value.st_ino, value.st_size,
                                   value.st_mtime_ns, value.st_ctime_ns)
        if signature(before) != signature(after) or signature(after) != signature(observed):
            raise PdfIntegrityError("registered source changed during verification")
        if size != after.st_size or not hmac.compare_digest(digest.hexdigest(), expected_sha256):
            raise PdfIntegrityError("registered source hash drift")
        return after
    except OSError:
        raise PdfIntegrityError("registered source unavailable") from None


class LeasedFileResponse(FileResponse):
    """Keep download capacity until a stream completes, fails or times out."""

    def __init__(self, *args, release_slot, stream_timeout_seconds, **kwargs):
        super().__init__(*args, **kwargs)
        self.release_slot = release_slot
        self.stream_timeout_seconds = stream_timeout_seconds

    async def __call__(self, scope, receive, send):
        try:
            await asyncio.wait_for(super().__call__(scope, receive, send), self.stream_timeout_seconds)
        finally:
            self.release_slot()


class AuditSink:
    def __init__(self, path):
        self.path = Path(path) if path is not None else None
        self.lock = threading.Lock()
        if self.path is not None:
            if self.path.is_symlink():
                raise ValueError("audit path must not be a symlink")
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record):
        if self.path is None:
            return
        payload = json.dumps(record, ensure_ascii=True, allow_nan=False) + "\n"
        with self.lock:
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            flags |= getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.path, flags, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())


class RequestBoundary:
    """Bound a streamed body before parsing and fail closed if audit cannot persist."""

    def __init__(self, app, *, policy, audit):
        self.app, self.policy, self.audit = app, policy, audit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        state = scope.setdefault("state", {})
        state["request_id"] = uuid4().hex
        audit_failed = False
        response_started = False

        async def guarded_send(message):
            nonlocal audit_failed, response_started
            if message["type"] == "http.response.start":
                record = {"timestamp": datetime.now(timezone.utc).isoformat(),
                          "request_id": state["request_id"],
                          "principal_id": state.get("principal_id"),
                          "tenant_id": state.get("tenant_id"),
                          "document_id": state.get("document_id"),
                          "status": state.get("outcome", str(message["status"])),
                          "http_status": message["status"],
                          "latency_ms": round((time.monotonic() - started) * 1000, 3)}
                try:
                    self.audit.write(record)
                except (OSError, ValueError):
                    audit_failed = True
                    message = {"type": "http.response.start", "status": 503,
                               "headers": [(b"content-type", b"application/json")]}
                message["headers"] = list(message.get("headers", [])) + [
                    (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                    (b"x-request-id", state["request_id"].encode("ascii"))]
                response_started = True
                await send(message)
                if audit_failed:
                    await send({"type": "http.response.body", "body": b'{"detail":"AUDIT_UNAVAILABLE"}'})
            elif not audit_failed:
                await send(message)

        async def refuse(status, detail):
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, guarded_send)

        if scope.get("query_string"):
            await refuse(400, "QUERY_PARAMETERS_NOT_SUPPORTED")
            return
        if scope["method"] == "POST":
            headers = dict(scope.get("headers", []))
            content_type = headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower()
            if content_type != b"application/json":
                await refuse(415, "JSON_REQUIRED")
                return
            parts, size = [], 0
            deadline = time.monotonic() + self.policy.body_timeout_seconds
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    message = await asyncio.wait_for(receive(), remaining)
                    if message["type"] == "http.disconnect":
                        return
                    if message["type"] != "http.request":
                        await refuse(400, "INVALID_REQUEST")
                        return
                    size += len(message.get("body", b""))
                    if size > self.policy.max_body_bytes:
                        await refuse(413, "BODY_TOO_LARGE")
                        return
                    parts.append(message.get("body", b""))
                    if not message.get("more_body", False):
                        break
            except TimeoutError:
                await refuse(408, "BODY_TIMEOUT")
                return
            replay = deque([{"type": "http.request", "body": b"".join(parts), "more_body": False}])
            original_receive = receive

            async def receive():
                return replay.popleft() if replay else await original_receive()

        try:
            await self.app(scope, receive, guarded_send)
        except Exception:
            if response_started:
                raise RuntimeError("RESPONSE_STREAM_ABORTED") from None
            await refuse(503, "SERVICE_UNAVAILABLE")


def credentials_from_environment(principals):
    """Resolve administrator-configured env names; never return a printable receipt."""
    result = {}
    for principal in principals:
        configured = dict(principal)
        name = configured.pop("credential_environment")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", name):
            raise ValueError("invalid credential environment name")
        key = os.environ.get(name)
        if not key or key in result:
            raise ValueError("missing or duplicate service credential")
        result[key] = configured
    return result


def create_app(copilots: dict[str, Copilot], credentials: dict[str, dict], *,
               audit_path: Path | None = None, shadow_only: bool = True,
               policy: ServicePolicy | None = None, review_store: ReviewStore | None = None) -> FastAPI:
    policy = policy or ServicePolicy()
    if type(shadow_only) is not bool or not copilots or not credentials:
        raise ValueError("explicit service configuration required")
    if review_store is not None and not isinstance(review_store, ReviewStore):
        raise ValueError("explicit review store required")
    registered_sources, registered_pdfs, registered_catalogs = {}, {}, {}
    for document_id, copilot in copilots.items():
        if not IDENTIFIER.fullmatch(document_id):
            raise ValueError("invalid registered document ID")
        sources = {fact.source_document_id for fact in getattr(copilot, "facts", ())}
        if len(sources) > 1:
            raise ValueError("each copilot must contain only one source document")
        registered_sources[document_id] = sources
        if review_store is not None:
            catalog = getattr(copilot, "catalog_identity", None)
            if not isinstance(catalog, dict) or set(catalog) != {
                    "source_document_id", "facts_sha256", "facts_manifest_sha256"}:
                raise ValueError("review snapshots require a verified catalog identity")
            if catalog["source_document_id"] not in sources or any(
                    not isinstance(catalog[key], str) or not re.fullmatch(r"[a-f0-9]{64}", catalog[key])
                    for key in ("facts_sha256", "facts_manifest_sha256")):
                raise ValueError("invalid review catalog identity")
            registered_catalogs[document_id] = dict(catalog)
        budget = getattr(copilot, "candidate_budget", None)
        if type(budget) is not int or not 1 <= budget <= 200:
            raise ValueError("candidate budget out of serving bounds")
        pdf_path = getattr(copilot, "document_pdf_path", None)
        pdf_sha = getattr(copilot, "document_pdf_sha256", None)
        if pdf_path is not None or pdf_sha is not None:
            if not isinstance(pdf_path, (str, Path)) or not isinstance(pdf_sha, str):
                raise ValueError("PDF requires a verified path and SHA-256 together")
            path = Path(pdf_path)
            if not path.is_absolute() or path.suffix.lower() != ".pdf" or path.is_symlink():
                raise ValueError("invalid registered PDF path")
            if not re.fullmatch(r"[a-f0-9]{64}", pdf_sha):
                raise ValueError("invalid registered PDF SHA-256")
            registered_pdfs[document_id] = (path, pdf_sha)
    principals, owners, source_owners = {}, {}, {}
    for key, configured in credentials.items():
        if not isinstance(key, str) or not 24 <= len(key) <= 4096 or not key.isascii() or any(c.isspace() for c in key):
            raise ValueError("service credential must be an opaque high-entropy token")
        value = dict(configured)
        if set(value) - {"principal_id", "tenant_id", "document_ids", "roles"}:
            raise ValueError("unexpected principal configuration")
        for name in ("principal_id", "tenant_id"):
            if not isinstance(value.get(name), str) or not IDENTIFIER.fullmatch(value[name]):
                raise ValueError("invalid principal identity")
        documents = value.get("document_ids")
        roles = value.get("roles", ["analyst"])
        if not isinstance(documents, list) or not documents or any(d not in copilots for d in documents):
            raise ValueError("explicit existing document permissions required")
        if not isinstance(roles, list) or not roles or set(roles) - {"analyst", "query_spec_operator", "reviewer"}:
            raise ValueError("invalid principal roles")
        value["document_ids"], value["roles"] = frozenset(documents), frozenset(roles)
        for document in documents:
            previous = owners.setdefault(document, value["tenant_id"])
            if previous != value["tenant_id"]:
                raise ValueError("cross-tenant document registration prohibited")
            for source_id in registered_sources[document]:
                previous_source_owner = source_owners.setdefault(source_id, value["tenant_id"])
                if previous_source_owner != value["tenant_id"]:
                    raise ValueError("cross-tenant source document alias prohibited")
        identity = (value["tenant_id"], value["principal_id"])
        if identity in principals and principals[identity] != value:
            raise ValueError("ambiguous principal permissions")
        principals[identity] = value
    registered = dict(copilots)
    key_entries = [(key.encode("ascii"), dict(value)) for key, value in credentials.items()]
    audit = AuditSink(audit_path)
    slots, inflight = asyncio.Semaphore(policy.max_concurrency), set()
    request_times = {identity: deque() for identity in principals}
    bearer = HTTPBearer(auto_error=False)
    app = FastAPI(title="FinAgent v1.1 analyst copilot", version="1.1.0", debug=False,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(RequestBoundary, policy=policy, audit=audit)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({"detail": "INVALID_REQUEST"}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        return JSONResponse({"detail": "SERVICE_UNAVAILABLE"}, status_code=503)

    async def authorize(request: Request, supplied: HTTPAuthorizationCredentials | None = Depends(bearer)):
        selected = None
        token = supplied.credentials.encode("utf-8") if supplied else b""
        if len(token) <= 4096:
            for key, candidate in key_entries:
                if hmac.compare_digest(key, token):
                    selected = principals[(candidate["tenant_id"], candidate["principal_id"])]
        if selected is None:
            raise HTTPException(401, "AUTHENTICATION_REQUIRED", headers={"WWW-Authenticate": "Bearer"})
        request.state.principal_id = selected["principal_id"]
        request.state.tenant_id = selected["tenant_id"]
        window = request_times[(selected["tenant_id"], selected["principal_id"])]
        now = time.monotonic()
        while window and now - window[0] >= 60:
            window.popleft()
        if len(window) >= policy.rate_per_minute:
            raise HTTPException(429, "RATE_LIMITED", headers={"Retry-After": "60"})
        window.append(now)
        return selected

    def check_document_access(document_id, request, principal):
        if not IDENTIFIER.fullmatch(document_id) or document_id not in principal["document_ids"]:
            raise HTTPException(403, "DOCUMENT_ACCESS_DENIED")
        request.state.document_id = document_id

    def validate_response_budget(result):
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(encoded) > policy.max_response_bytes:
            raise ValueError("response budget exceeded")

    async def run_bounded(function, *args, timeout_detail="ANSWER_TIMEOUT", retain_slot=False):
        try:
            await asyncio.wait_for(slots.acquire(), policy.queue_timeout_seconds)
        except TimeoutError:
            raise HTTPException(503, "CAPACITY_EXHAUSTED", headers={"Retry-After": "1"}) from None
        worker = asyncio.create_task(asyncio.to_thread(function, *args))
        inflight.add(worker)
        lease = {"released": False, "abandoned": False}

        def release_slot():
            if not lease["released"]:
                lease["released"] = True
                slots.release()

        def abandon_worker():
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
            result = await asyncio.wait_for(asyncio.shield(worker), policy.answer_timeout_seconds)
            return (result, release_slot) if retain_slot else result
        except TimeoutError:
            # The thread is not killed; its slot stays occupied until it really finishes.
            abandon_worker()
            raise HTTPException(504, timeout_detail) from None
        except PdfIntegrityError:
            abandon_worker()
            raise HTTPException(409, "DOCUMENT_INTEGRITY_FAILURE") from None
        except ReviewAccessDenied:
            abandon_worker()
            raise HTTPException(403, "REVIEW_ACCESS_DENIED") from None
        except ReviewNotFound:
            abandon_worker()
            raise HTTPException(404, "REVIEW_DRAFT_NOT_FOUND") from None
        except ReviewConflict:
            abandon_worker()
            raise HTTPException(409, "REVIEW_REVISION_CONFLICT") from None
        except ReviewError:
            abandon_worker()
            raise HTTPException(422, "INVALID_REVIEW_ACTION") from None
        except asyncio.CancelledError:
            abandon_worker()
            raise
        except Exception:
            abandon_worker()
            raise HTTPException(503, "SERVICE_UNAVAILABLE") from None

    def workbench_asset(name):
        allowed = {"index.html": "text/html", "app.js": "text/javascript", "style.css": "text/css",
                   "vendor/lucide.js": "text/javascript"}
        if name not in allowed:
            raise HTTPException(404, "ASSET_NOT_FOUND")
        static_root = Path(__file__).resolve().parents[2] / "static"
        path = static_root / name
        if (not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(static_root.resolve())
                or any(parent.is_symlink() for parent in path.parents)):
            raise HTTPException(404, "ASSET_NOT_FOUND")
        return FileResponse(path, media_type=allowed[name], headers={
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self' blob:; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})

    @app.get("/", include_in_schema=False)
    async def workbench():
        return workbench_asset("index.html")

    @app.get("/static/{asset:path}", include_in_schema=False)
    async def static_asset(asset: str):
        return workbench_asset(asset)

    @app.get("/health")
    async def health():
        return {"status": "UP", "mode": "SHADOW" if shadow_only else "ANALYST_COPILOT",
                "production_verified": False}

    @app.get("/v1/documents")
    async def documents(principal=Depends(authorize)):
        return {"documents": [{"document_id": name,
                               "fact_count": len(getattr(registered[name], "facts", ()))}
                              for name in sorted(principal["document_ids"])]}

    @app.get("/v1/session")
    async def session(principal=Depends(authorize)):
        return {"principal_id": principal["principal_id"], "tenant_id": principal["tenant_id"],
                "roles": sorted(principal["roles"]), "document_ids": sorted(principal["document_ids"])}

    def require_review_store():
        if review_store is None:
            raise HTTPException(404, "REVIEW_STORE_NOT_CONFIGURED")
        return review_store

    @app.get("/v1/reviews")
    async def reviews(request: Request, principal=Depends(authorize)):
        target = require_review_store()
        result = await run_bounded(target.list_drafts, principal, timeout_detail="REVIEW_STORE_TIMEOUT")
        response = {"drafts": result, "production_verified": False, "automatic_release_authorized": False}
        validate_response_budget(response)
        request.state.outcome = "REVIEW_SUMMARIES"
        return response

    @app.get("/v1/reviews/{draft_id}")
    async def review_detail(draft_id: str, request: Request, principal=Depends(authorize)):
        target = require_review_store()
        result = await run_bounded(target.get, principal, draft_id, timeout_detail="REVIEW_STORE_TIMEOUT")
        validate_response_budget(result)
        request.state.document_id = result["snapshot"]["document_id"]
        request.state.outcome = "IMMUTABLE_REVIEW_DRAFT"
        return result

    @app.post("/v1/reviews/{draft_id}/events")
    async def review_event(draft_id: str, body: ReviewRequest, request: Request, principal=Depends(authorize)):
        target = require_review_store()
        if "reviewer" not in principal["roles"]:
            raise HTTPException(403, "EXPLICIT_REVIEWER_REQUIRED")

        def append_review():
            detail = target.get(principal, draft_id)
            result = target.review(principal, draft_id, expected_revision=body.expected_revision,
                                   action=body.action, comment=body.comment)
            return detail["snapshot"]["document_id"], result

        document_id, result = await run_bounded(append_review, timeout_detail="REVIEW_STORE_TIMEOUT")
        validate_response_budget(result)
        request.state.document_id = document_id
        request.state.outcome = "HUMAN_REVIEW_EVENT_RECORDED"
        return result

    @app.get("/v1/documents/{document_id}/pdf")
    async def source_pdf(document_id: str, request: Request, principal=Depends(authorize)):
        check_document_access(document_id, request, principal)
        if document_id not in registered_pdfs:
            raise HTTPException(404, "PDF_NOT_REGISTERED")
        requested_range = request.headers.get("range")
        if requested_range and not re.fullmatch(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)", requested_range):
            raise HTTPException(416, "SINGLE_BYTE_RANGE_REQUIRED")
        path, expected_sha = registered_pdfs[document_id]
        observed, release_slot = await run_bounded(verify_registered_pdf, path, expected_sha, policy.max_pdf_bytes,
                                                  timeout_detail="DOCUMENT_VERIFICATION_TIMEOUT", retain_slot=True)
        request.state.outcome = "SOURCE_PDF_VERIFIED"
        try:
            return LeasedFileResponse(path, media_type="application/pdf", filename=document_id + ".pdf",
                                      content_disposition_type="inline", stat_result=observed,
                                      headers={"X-Document-SHA256": expected_sha}, release_slot=release_slot,
                                      stream_timeout_seconds=policy.answer_timeout_seconds)
        except Exception:
            release_slot()
            raise HTTPException(503, "SERVICE_UNAVAILABLE") from None

    def retrieve_sourced_candidates(document_id, query, max_results):
        copilot = registered[document_id]
        output = copilot.retriever.retrieve(OperandSpec(role="value", metric=query, period_end=None))
        if not isinstance(output, dict) or not isinstance(output.get("candidates"), list):
            raise ValueError("invalid search response")
        results = []
        for rank, candidate in enumerate(output["candidates"][:max_results], 1):
            fact = copilot.retriever.by_id[candidate["fact_id"]]
            if fact.source_document_id not in registered_sources[document_id]:
                raise ValueError("candidate escaped registered document")
            citation = {name: getattr(fact, name) for name in (
                "source_document_id", "source_unit_id", "table_id", "block_id", "page", "row", "col")}
            if document_id in registered_pdfs:
                citation["pdf_url"] = f"/v1/documents/{document_id}/pdf#page={fact.page}"
            results.append({"rank": rank, "fact": fact.to_dict(), "retrieval": candidate,
                            "citation": citation})
        result = {"status": "SEARCH_CANDIDATES_ONLY", "candidates": results,
                  "retrieval_trace": output.get("trace", {})}
        validate_response_budget(result)
        return result

    @app.post("/v1/search")
    async def search(body: SearchRequest, request: Request, principal=Depends(authorize)):
        check_document_access(body.document_id, request, principal)
        result = await run_bounded(retrieve_sourced_candidates, body.document_id, body.query, body.max_results,
                                   timeout_detail="SEARCH_TIMEOUT")
        request.state.outcome = "SOURCED_FACT_CANDIDATES"
        return {"request_id": request.state.request_id, "document_id": body.document_id,
                "delivery_mode": "SOURCED_FACT_CANDIDATES", "production_verified": False,
                "requires_human_review": True, "result": result}

    @app.post("/v1/answer")
    async def answer(body: AnswerRequest, request: Request, principal=Depends(authorize)):
        check_document_access(body.document_id, request, principal)
        if not principal["roles"].intersection({"analyst", "query_spec_operator"}):
            raise HTTPException(403, "DRAFT_AUTHOR_ROLE_REQUIRED")
        if body.query_spec is not None and "query_spec_operator" not in principal["roles"]:
            raise HTTPException(403, "TRUSTED_QUERY_SPEC_REQUIRED")
        try:
            spec = QuerySpec.from_dict(body.query_spec) if body.query_spec is not None else parse_question(body.question)
            if spec.question and spec.question != body.question:
                raise ValueError("query spec question mismatch")
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, "INVALID_QUERY_SPEC") from None
        result = await run_bounded(registered[body.document_id].answer, body.question, spec)
        try:
            if not isinstance(result, dict) or not isinstance(result.get("status"), str):
                raise ValueError("invalid engine response")
            citations = result.get("citations", [])
            if not isinstance(citations, list) or any(
                    not isinstance(citation, dict) or citation.get("source_document_id") not in registered_sources[body.document_id]
                    for citation in citations):
                raise ValueError("answer citation escaped registered document")
            if result["status"] == "VERIFIED_DRAFT" and not citations:
                raise ValueError("verified source draft requires citations")
            validate_response_budget(result)
        except Exception:
            raise HTTPException(503, "SERVICE_UNAVAILABLE") from None
        request.state.outcome = "SHADOW_RECOMMENDATION" if shadow_only else "ANALYST_REVIEW_REQUIRED"
        response = {"request_id": request.state.request_id, "document_id": body.document_id,
                    "delivery_mode": request.state.outcome, "production_verified": False,
                    "requires_human_review": True, "result": result}
        if review_store is not None:
            response["review"] = await run_bounded(review_store.save_draft, principal, body.document_id,
                                                    request.state.request_id, body.question,
                                                    spec.to_dict(), result, registered_catalogs[body.document_id],
                                                    timeout_detail="REVIEW_STORE_TIMEOUT")
        validate_response_budget(response)
        return response

    return app
