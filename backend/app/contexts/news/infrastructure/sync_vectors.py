"""Offline News dense index. Chat ranking does not import this module."""

from __future__ import annotations

import hashlib
import math
import re
import struct
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5

import httpx
from app.contexts.news.application.focus_matching import article_sentence_breaks
from app.contexts.news.domain.models import content_sha256
from app.contexts.news.infrastructure.artifacts import MAX_PUBLISHER_EXCERPT_CHARS
from app.contexts.news.infrastructure.semantic_retrieval import Encoder, _sentence_model
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID

if TYPE_CHECKING:
    from app.contexts.news.infrastructure.sync_jobs import SyncItem

DIMENSION = 1024
_CHARS = 1000
_OVERLAP = 180
_FP32 = struct.Struct(f"<{DIMENSION}f")


class BGEEncoder:
    """One process-local, offline BGE-M3 instance in the dedicated CPU worker."""

    def __init__(self, model_path: str, *, threads: int = 2, low_memory: bool = False):
        if not 1 <= threads <= 16:
            raise ValueError("News CPU thread count out of range")
        self.path = model_path
        self.threads = threads
        self.low_memory = low_memory
        self.model = None

    def warmup(self) -> None:
        if self.model is None:
            import torch

            torch.set_num_threads(self.threads)
            if self.low_memory:
                from sentence_transformers import SentenceTransformer

                model = SentenceTransformer(
                    self.path,
                    device="cpu",
                    local_files_only=True,
                    model_kwargs={"torch_dtype": torch.float16, "low_cpu_mem_usage": True},
                )
            else:
                model = _sentence_model(self.path, "cpu", False)
            if model.get_sentence_embedding_dimension() != DIMENSION:
                raise ValueError("Expected BGE-M3 dense model")
            self.model = model

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        self.warmup()
        assert self.model is not None
        embeddings = self.model.encode(
            texts,
            batch_size=len(texts),
            normalize_embeddings=False,
            show_progress_bar=False,
            convert_to_tensor=True,
        )
        # Normalize in FP32 even when the model weights use CPU FP16.
        import torch

        return torch.nn.functional.normalize(embeddings.float(), dim=1).tolist()


def _sentence_spans(text: str) -> Iterator[tuple[int, int]]:
    """Reuse the News sentence boundary rule, retaining exact source offsets."""
    start = 0
    for boundary in article_sentence_breaks(text):
        if start < boundary.start():
            yield start, boundary.start()
        start = boundary.end()
    if start < len(text):
        yield start, len(text)


def chunk_spans(text: str) -> Iterator[tuple[int, int]]:
    """Pack whole sentences. Overlap the last short sentence where it fits."""
    start = end = last = 0
    for a, b in _sentence_spans(text):
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if a == b:
            continue
        if end > start and b - start > _CHARS:
            yield start, end
            if last > start and end - last <= _OVERLAP and b - last <= _CHARS:
                start = last
            else:
                start = end = a
        # Only an oversized individual sentence requires a mid-sentence cut.
        while b - a > _CHARS:
            cut = text.rfind(" ", a + _CHARS // 2, a + _CHARS)
            if cut < 0:
                cut = a + _CHARS
            yield a, cut
            a = cut - _OVERLAP
        if start == end:
            start = a
        last, end = a, b
    if end > start:
        yield start, end


def _timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:  # SQLite round-trips stored UTC without tzinfo.
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _vector_hash(vector: list[float]) -> str:
    if (
        not isinstance(vector, list)
        or len(vector) != DIMENSION
        or not math.isclose(sum(x * x for x in vector), 1.0, abs_tol=1e-3)
    ):
        raise ValueError("Expected a normalized BGE-M3 vector")
    return hashlib.sha256(_FP32.pack(*vector)).hexdigest()


def _point_id(profile: str, revision: str, kind: str, ordinal: int) -> str:
    return str(uuid5(NAMESPACE_URL, f"news/{profile}/{revision}/{kind}/{ordinal}"))


def _points(item: SyncItem, companies: list[str] | None) -> Iterator[tuple[str, dict, str]]:
    source = item.source
    publisher = SOURCE_BY_ID[source.source_id]
    if not source.text.strip() or content_sha256(source.text) != source.content_hash:
        raise ValueError("Missing or corrupt retained News text")
    if source.retention == "excerpt":
        if len(source.text) > MAX_PUBLISHER_EXCERPT_CHARS:
            raise ValueError("Oversize News excerpt")
    elif (
        source.retention != "full"
        or publisher.source_type != "primary"
        or not publisher.full_text_retention
    ):
        raise ValueError("Full text retention not permitted")
    shared = {
        "document_id": item.document_id,
        "document_version": source.source_content_hash,
        "source_id": source.source_id,
        "tickers": item.annotations.get("tickers", []),
        "companies": companies or [],
        "published_at": _timestamp(source.published_at),
        "available_at": _timestamp(source.available_at),
        "content_hash": source.content_hash,
        "model_version": item.model_version,
    }
    for i, (start, end) in enumerate(chunk_spans(source.text)):
        passage = source.text[start:end]
        # The article point represents the headline plus the lead passage.
        for kind in ("article", "chunk") if i == 0 else ("chunk",):
            body = f"{source.title}\n{passage}" if kind == "article" else passage
            point_id = _point_id(item.model_version, item.document_id, kind, i)
            payload = {
                **shared,
                "kind": kind,
                "chunk_id": i if kind == "chunk" else None,
                "char_start": start,
                "char_end": end,
                "input_hash": content_sha256(body),
            }
            yield point_id, payload, body


class NewsVectors:
    """Reconcile immutable revisions by deterministic ID, in bounded dense batches."""

    def __init__(
        self,
        url: str,
        collection: str,
        model_version: str,
        encoder: Encoder,
        *,
        batch_size: int = 4,
        api_key: str | None = None,
        timeout: float = 15,
        transport: httpx.BaseTransport | None = None,
    ):
        if not re.fullmatch(r"news_[A-Za-z0-9_-]{1,120}", collection):
            raise ValueError("Expected a dedicated news_ collection")
        if not (1 <= batch_size <= 16 and model_version.strip() and timeout > 0):
            raise ValueError("Invalid News vector configuration")
        self.encoder = encoder
        self.model_version = model_version
        self.batch_size = batch_size
        self.path = f"/collections/{collection}"
        self.client = httpx.Client(
            base_url=url,
            headers={"api-key": api_key} if api_key else {},
            timeout=timeout,
            trust_env=False,
            transport=transport,
        )

    def close(self) -> None:
        self.client.close()

    def ensure_collection(self) -> None:
        response = self.client.get(self.path)
        if response.status_code == 404:
            # Normalized dense vectors use Dot to preserve exact FP32 bytes.
            created = self.client.put(
                self.path, json={"vectors": {"size": DIMENSION, "distance": "Dot"}}
            )
            if created.status_code != 409:
                created.raise_for_status()
            response = self.client.get(self.path)
        vectors = response.raise_for_status().json()["result"]["config"]["params"]["vectors"]
        if (
            vectors.get("size") != DIMENSION
            or vectors.get("distance") != "Dot"
            or vectors.get("datatype") not in (None, "float32")
        ):
            raise ValueError("Incompatible News Qdrant collection")

    def _read(self, ids: list[str]) -> dict[str, dict]:
        body = {"ids": ids, "with_payload": True, "with_vector": True}
        response = self.client.post(self.path + "/points", json=body)
        return {point["id"]: point for point in response.raise_for_status().json()["result"]}

    @staticmethod
    def _reusable(point: dict, payload: dict) -> bool:
        saved = point.get("payload") or {}
        if (
            saved.get("model_version") != payload["model_version"]
            or saved.get("input_hash") != payload["input_hash"]
        ):
            return False
        try:
            return _vector_hash(point.get("vector")) == saved.get("vector_hash")
        except (ValueError, TypeError):
            return False

    def _sync_batch(
        self, batch: list[tuple[str, dict, str]], *, check_only: bool, related: str | None
    ) -> bool:
        stored = self._read([pid for pid, _, _ in batch])
        missing, changes = [], []
        for pid, payload, body in batch:
            current = stored.get(pid, {})
            if not self._reusable(current, payload):
                missing.append((pid, payload, body))
                continue
            payload["vector_hash"] = current["payload"]["vector_hash"]
            if payload != current["payload"]:
                changes.append({"id": pid, "payload": payload, "vector": current["vector"]})
        if not missing and not changes:
            return True
        if check_only:
            return False
        if missing and related:
            # Reuse only when both the exact model input and FP32 bytes verify.
            ids = [
                _point_id(self.model_version, related, meta["kind"], meta["chunk_id"] or 0)
                for _, meta, _ in missing
            ]
            previous = self._read(ids)
            outstanding = []
            for record, other in zip(missing, ids, strict=True):
                pid, payload, _ = record
                old = previous.get(other, {})
                if not self._reusable(old, payload):
                    outstanding.append(record)
                    continue
                payload["vector_hash"] = old["payload"]["vector_hash"]
                changes.append({"id": pid, "payload": payload, "vector": old["vector"]})
            missing = outstanding
        if missing:
            vectors = self.encoder.encode([text for _, _, text in missing])
            for (pid, payload, _), vector in zip(missing, vectors, strict=True):
                payload["vector_hash"] = _vector_hash(vector)
                changes.append({"id": pid, "payload": payload, "vector": vector})
        response = self.client.put(
            self.path + "/points", params={"wait": "true"}, json={"points": changes}
        )
        response.raise_for_status()
        actual = self._read([point["id"] for point in changes])
        for expected in changes:
            point = actual.get(expected["id"], {})
            payload = expected["payload"]
            if point.get("payload") != payload or not self._reusable(point, payload):
                raise ValueError("Qdrant News write verification failed")
        return True

    def _reconcile(
        self,
        item: SyncItem,
        companies,
        *,
        check_only: bool,
        heartbeat: Callable[[], None] | None = None,
    ) -> int:
        if item.model_version != self.model_version:
            raise ValueError("Wrong News model revision")

        def flush(batch):
            if heartbeat:
                heartbeat()
            return self._sync_batch(
                batch, check_only=check_only, related=getattr(item, "related_revision", None)
            )

        count = 0
        batch = []
        for point in _points(item, companies):
            batch.append(point)
            count += 1
            if len(batch) == self.batch_size:
                if not flush(batch):
                    return -1
                batch.clear()
        if batch and not flush(batch):
            return -1
        if count < 2:
            raise ValueError("News article has no embeddable passage")
        return count - 1

    def sync(
        self,
        item: SyncItem,
        companies: list[str] | None = None,
        *,
        heartbeat: Callable[[], None] | None = None,
    ) -> int:
        """Return passage count, excluding the one article-level vector."""
        return self._reconcile(item, companies, check_only=False, heartbeat=heartbeat)

    def verify(self, item: SyncItem, companies: list[str] | None = None) -> bool:
        count = self._reconcile(item, companies, check_only=True)
        return count > 0 and item.chunk_count in (None, count)

    def query(self, text: str, limit: int = 5) -> list[dict]:
        """Operator-only smoke probe, never a Chat retrieval route."""
        (vector,) = self.encoder.encode([text])
        _vector_hash(vector)
        response = self.client.post(
            self.path + "/points/query",
            json={
                "query": vector,
                "limit": limit,
                "with_payload": True,
                "filter": {
                    "must": [{"key": "model_version", "match": {"value": self.model_version}}]
                },
            },
        )
        return response.raise_for_status().json()["result"]["points"]
