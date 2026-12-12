"""Read-only News search. The API never loads the encoder or writes to Qdrant."""

from __future__ import annotations

import math
import os
import re
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import httpx
from app.contexts.news.domain.models import content_sha256
from app.contexts.news.infrastructure.models import (
    NewsDocumentRecord,
    NewsSyncRecord,
    SourceDocumentRecord,
)
from app.contexts.news.infrastructure.sync_vectors import _point_id, _vector_hash
from sqlalchemy import select
from sqlalchemy.orm import Session

REVISION = "5617a9f61b028005a4858fdac845db406aefb181"


def model_version() -> str:
    half = os.getenv("NEWS_EMBED_FP16", "true").lower() == "true"
    return "BAAI/bge-m3@" + REVISION + ("-fp16" if half else "-fp32") + "-chunks-v1"


class DenseUnavailable(RuntimeError):
    """No usable dense route for this request."""


@dataclass(frozen=True)
class DenseHit:
    document_id: str
    start: int
    end: int
    score: float


class SharedEncoder:
    """Serialize ML batches and reject busy queries instead of growing a queue."""

    def __init__(self, encoder):
        self.encoder = encoder
        self.lock = threading.Lock()

    def encode(self, texts: list[str]) -> list[list[float]]:
        with self.lock:
            return self.encoder.encode(texts)

    def query(self, text: str) -> list[float]:
        # Give a short ETL batch time to finish before falling back to SQL.
        if not self.lock.acquire(timeout=1.5):
            raise DenseUnavailable("News encoder busy")
        try:
            (vector,) = self.encoder.encode([text])
            _vector_hash(vector)
            return vector
        finally:
            self.lock.release()


def _timeout(name: str, default: float) -> float:
    seconds = float(os.getenv(name, str(default)))
    if not 0 < seconds <= 120:
        raise ValueError("Invalid News timeout")
    return seconds


def _object_text(store, key: str, digest: str) -> str:
    # Limit the proxy strictly to immutable, mirror-generated News text keys.
    if (
        not re.fullmatch(
            r"news/v1/[\w-]+/\d{4}/\d{2}/\d{2}/[\w-]{1,128}/[0-9a-f]{64}/[0-9a-f]{64}\.txt", key
        )
        or key.rsplit("/", 1)[1] != digest + ".txt"
    ):
        raise ValueError("Invalid News object key")
    reply = store.client.get_object(Bucket=store.bucket, Key=key)
    stream = reply["Body"]
    try:
        size = reply["ContentLength"]
        if not 0 < size <= 2_000_000:
            raise ValueError("Unexpected News object length")
        data = stream.read(size + 1)
    finally:
        stream.close()
    text = data.decode("utf-8")
    if len(data) != size or content_sha256(text) != digest:
        raise ValueError("News object integrity failure")
    return text


def worker_app(encoder: SharedEncoder, store):
    """Private Compose network only. No model credentials or S3 keys in Chat."""
    from fastapi import FastAPI, HTTPException

    app = FastAPI(openapi_url=None)
    storage_slots = threading.BoundedSemaphore(2)

    @app.get("/ready")
    def ready():
        return {"model_version": model_version()}

    @app.post("/embed")
    def embed(body: dict[str, str]):
        question = body.get("query", "").strip()
        if not 0 < len(question) <= 2000:
            raise HTTPException(422)
        try:
            vector = encoder.query(question)
        except Exception:
            raise HTTPException(503) from None
        return {"model_version": model_version(), "vector": vector}

    @app.post("/sources")
    def sources(body: dict[str, tuple[str, str]]):
        if not 0 < len(body) <= 64:
            raise HTTPException(422)
        if not storage_slots.acquire(blocking=False):
            raise HTTPException(503)
        try:
            deadline = time.monotonic() + _timeout("NEWS_OBJECT_TIMEOUT", 2.5)
            result = {}
            remaining_bytes = 4_000_000
            for doc_id, (key, digest) in body.items():
                if time.monotonic() >= deadline:
                    break
                try:
                    text = _object_text(store, key, digest)
                    remaining_bytes -= len(text.encode("utf-8"))
                    if remaining_bytes < 0:
                        break
                    result[doc_id] = text
                except ValueError:
                    continue
                except Exception:
                    # Storage outage. Return verified articles so far and let
                    # Chat hydrate the rest from its original SQL source.
                    break
            return result
        finally:
            storage_slots.release()

    return app


def source_keys(session: Session, ids: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Resolve only the selected immutable SQL revisions. No HTTP under DB locks."""
    if not ids:
        return {}
    job, doc, src = NewsSyncRecord, NewsDocumentRecord, SourceDocumentRecord
    rows = session.execute(
        select(job.document_id, job.object_key, src.content_hash, src.source_content_hash)
        .join(doc, doc.id == job.document_id)
        .join(src, src.id == doc.source_document_id)
        .where(
            job.model_version == model_version(),
            job.document_id.in_(ids),
            job.stored_at.is_not(None),
            job.object_key.is_not(None),
        )
    )
    return {
        doc_id: (key, digest)
        for doc_id, key, digest, version in rows
        if key and key.endswith(f"/{version}/{digest}.txt")
    }


def _worker_url() -> str:
    return os.getenv("NEWS_QUERY_EMBED_URL", "http://news-sync:8091").rstrip("/")


def read_sources(keys: Mapping[str, tuple[str, str]]) -> dict[str, str]:
    """Return verified text only. A missing entry signals SQL fallback."""
    if not keys:
        return {}
    try:
        with httpx.Client(trust_env=False, timeout=_timeout("NEWS_OBJECT_TIMEOUT", 2.5)) as client:
            response = client.post(_worker_url() + "/sources", json=dict(keys))
            texts = response.raise_for_status().json()
        return {
            doc_id: text
            for doc_id, text in texts.items()
            if doc_id in keys and isinstance(text, str) and content_sha256(text) == keys[doc_id][1]
        }
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError, TypeError):
        return {}


def _validated_hit(point: dict, kind: str, allowed: Mapping[str, tuple[str, str]]) -> DenseHit:
    payload = point["payload"]
    identifier = payload["document_id"]
    ordinal = payload["chunk_id"]
    start, end = payload["char_start"], payload["char_end"]
    score = float(point["score"])
    if (
        allowed.get(identifier) != (payload["content_hash"], payload["document_version"])
        or payload["model_version"] != model_version()
        or payload["kind"] != kind
        or (kind == "article" and ordinal is not None)
        or (kind == "chunk" and (type(ordinal) is not int or ordinal < 0))
        or point["id"] != _point_id(model_version(), identifier, kind, ordinal or 0)
        or type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= start + 1000
        or not math.isfinite(score)
        or not -1.001 <= score <= 1.001
    ):
        raise DenseUnavailable("Invalid News search result")
    return DenseHit(identifier, start, end, score)


def _search(
    client: httpx.Client,
    query: str,
    allowed: Mapping[str, tuple[str, str]],
    limit: int,
) -> list[DenseHit]:
    collection = os.getenv("NEWS_VECTOR_COLLECTION", "news_bge_m3_v1")
    if not re.fullmatch(r"news_[A-Za-z0-9_-]{1,120}", collection):
        raise DenseUnavailable("Expected a dedicated News collection")
    url = os.getenv("NEWS_VECTOR_URL", "http://qdrant:6333").rstrip("/")
    path = f"{url}/collections/{collection}/points/query/groups"
    key = os.getenv("NEWS_VECTOR_KEY")
    result = (
        client.post(
            _worker_url() + "/embed",
            json={"query": query},
            timeout=_timeout("NEWS_EMBED_TIMEOUT", 3),
        )
        .raise_for_status()
        .json()
    )
    if result["model_version"] != model_version():
        raise DenseUnavailable("News encoder profile mismatch")
    vector = result["vector"]
    _vector_hash(vector)
    deadline = time.monotonic() + _timeout("NEWS_VECTOR_TIMEOUT", 2)
    # IDs are immutable revisions, pre-filtered in SQL by time, issuer, publisher,
    # and pinned manifest. Never shrink this scope to the newest candidates.
    best: dict[str, DenseHit] = {}
    for kind in ("article", "chunk"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DenseUnavailable("News dense search timed out")
        body = {
            "query": vector,
            "group_by": "document_id",
            "group_size": 1,
            "limit": limit,
            "with_payload": True,
            "with_vector": False,
            "filter": {
                "must": [
                    {"key": "document_id", "match": {"any": list(allowed)}},
                    {"key": "model_version", "match": {"value": model_version()}},
                    {"key": "kind", "match": {"value": kind}},
                ]
            },
        }
        response = client.post(
            path, json=body, headers={"api-key": key} if key else {}, timeout=remaining
        )
        groups = response.raise_for_status().json()["result"]["groups"]
        # For small scopes every indexed ID must have a group at both levels.
        # For larger scopes Qdrant's grouped search can be approximate.
        if (
            not groups
            or len(groups) > limit
            or len({group["id"] for group in groups}) != len(groups)
            or (len(allowed) <= limit and len(groups) != len(allowed))
        ):
            raise DenseUnavailable("Missing article or chunk index")
        for group in groups:
            hit = _validated_hit(group["hits"][0], kind, allowed)
            if group["id"] != hit.document_id:
                raise DenseUnavailable("News group mismatch")
            previous = best.get(hit.document_id)
            if previous is not None:
                # Both use Dot on normalized BGE-M3. Keep the stronger match for
                # ranking but always carry the best passage, not just the lead.
                hit = DenseHit(hit.document_id, hit.start, hit.end, max(previous.score, hit.score))
            best[hit.document_id] = hit
    return sorted(best.values(), key=lambda hit: (-hit.score, hit.document_id))[:limit]


def search_dense(
    query: str,
    allowed: Mapping[str, tuple[str, str]],
    *,
    limit: int = 64,
) -> list[DenseHit]:
    """Query the warm encoder once and search both levels of the existing collection."""
    if not allowed or not query.strip():
        return []
    if not 1 <= limit <= 1024:
        raise DenseUnavailable("Invalid News dense candidate limit")
    try:
        with httpx.Client(trust_env=False) as client:
            return _search(client, query, allowed, limit)
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        OverflowError,
        IndexError,
    ) as exc:
        raise DenseUnavailable("News dense route unavailable") from exc
