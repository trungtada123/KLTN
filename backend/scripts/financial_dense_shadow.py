"""Qdrant comparison for the sealed financial R2 dense-search boundary.

The original FAISS result is always returned in this phase. Keep the exact
top-20 FAISS call independent of the top-21 probe because ties can make the
order depend on the requested number of neighbors.
"""

from __future__ import annotations

import json
import logging
import math
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from time import perf_counter
from urllib.parse import urlsplit

import httpx

SCHEMA_VERSION = 1
TARGET_K = 20
DIMENSION = 1024
_POINT_NAMESPACE = uuid.UUID("34a2fb64-ecbd-4b64-aeb2-c10bd8faea73")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_COLLECTION = re.compile(r"[A-Za-z0-9_-]{1,128}")
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ShadowConfig:
    endpoint: str
    collection: str
    release_sha256: str
    epsilon: float
    timeout: float = 2.0
    api_key: str | None = None

    def __post_init__(self) -> None:
        url = urlsplit(self.endpoint)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or url.path.rstrip("/")
        ):
            raise ValueError("Configure a Qdrant HTTP(S) service origin")
        if not _COLLECTION.fullmatch(self.collection) or not _DIGEST.fullmatch(self.release_sha256):
            raise ValueError("Invalid Qdrant collection or release SHA-256")
        if not (math.isfinite(self.epsilon) and 0 <= self.epsilon < 1):
            raise ValueError("Invalid dense tie epsilon")
        if not (math.isfinite(self.timeout) and self.timeout > 0):
            raise ValueError("Invalid Qdrant HTTP timeout")

    def client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.endpoint,
            headers={"api-key": self.api_key} if self.api_key else {},
            timeout=self.timeout,
            trust_env=False,
        )


def point_id(
    release_sha256: str,
    document_id: str,
    pdf_sha256: str,
    chunks_sha256: str,
    position: int,
) -> str:
    name = json.dumps(
        [release_sha256, document_id, pdf_sha256, chunks_sha256, position],
        separators=(",", ":"),
    )
    return str(uuid.uuid5(_POINT_NAMESPACE, name))


class _ComparisonRejected(ValueError):
    """A safe, stable reason for an ineligible comparison."""


class DenseShadowIndex:
    """Intercept only the exact vector search that supplies RRF."""

    def __init__(
        self,
        index,
        config: ShadowConfig,
        *,
        document_id: str,
        pdf_sha256: str,
        chunks_sha256: str,
        chunk_ids: Sequence[str],
        sink: Callable[[dict], None],
        client: httpx.Client | None = None,
    ) -> None:
        if not document_id or not all(
            _DIGEST.fullmatch(digest) for digest in (pdf_sha256, chunks_sha256)
        ):
            raise ValueError("Invalid document or chunk-set SHA-256 for shadow comparison")
        self.index = index
        self.config = config
        self.chunk_ids = tuple(chunk_ids)
        self.sink = sink
        self.client = client
        self.scope = {
            "release_sha256": config.release_sha256,
            "document_id": document_id,
            "pdf_sha256": pdf_sha256,
            "chunks_sha256": chunks_sha256,
        }

    def search(self, query_vector, top_k: int):
        started = perf_counter()
        original = self.index.search(query_vector, top_k)
        original_seconds = perf_counter() - started
        trace = {
            "schema_version": SCHEMA_VERSION,
            **self.scope,
            "collection": self.config.collection,
            "epsilon": self.config.epsilon,
            "point_count": len(self.chunk_ids),
            "requested_top_k": top_k,
            "requested_backend": "qdrant_shadow",
            "rrf_backend": "faiss",
            "qdrant_called": False,
            "qdrant_search_called": False,
            "fallback_reason": None,
            "rank_comparison_eligible": False,
            "candidate_eligible": False,
            "ordered_parity": None,
            "faiss_search_seconds": original_seconds,
            "faiss_probe_seconds": None,
            "qdrant_count_seconds": None,
            "qdrant_search_seconds": None,
            "faiss_top20": [],
            "faiss_top21": [],
            "qdrant_top21": [],
            "ambiguity": [],
        }
        shadow_started = perf_counter()
        try:
            self._compare(query_vector, top_k, original, trace)
        except _ComparisonRejected as error:
            trace["fallback_reason"] = str(error)
        except httpx.TimeoutException:
            trace["fallback_reason"] = "qdrant_timeout"
        except httpx.HTTPStatusError as error:
            trace["fallback_reason"] = "qdrant_http_error"
            trace["qdrant_http_status"] = error.response.status_code
        except httpx.RequestError:
            trace["fallback_reason"] = "qdrant_unreachable"
        except (ValueError, TypeError, KeyError):
            trace["fallback_reason"] = "invalid_qdrant_response"
        finally:
            trace["shadow_seconds"] = perf_counter() - shadow_started
            try:
                self.sink(trace)
            except OSError:
                _LOGGER.warning("Could not write R2 dense shadow trace")
        return original

    def _compare(self, query_vector, top_k: int, original, trace: dict) -> None:
        if top_k != TARGET_K:
            raise _ComparisonRejected("unsupported_top_k")
        count = len(self.chunk_ids)
        if count < 1 or count != self.index.ntotal:
            raise _ComparisonRejected("local_index_count_mismatch")
        if (
            getattr(query_vector, "shape", None) != (1, DIMENSION)
            or str(query_vector.dtype) != "float32"
        ):
            raise _ComparisonRejected("invalid_query_vector")
        vector = query_vector[0].tolist()
        if not all(math.isfinite(value) for value in vector):
            raise _ComparisonRejected("invalid_query_vector")

        trace["faiss_top20"] = self._faiss_ranking(original, min(top_k, count))
        probe_size = min(top_k + 1, count)
        probe_started = perf_counter()
        try:
            probe = self.index.search(query_vector, probe_size) if count > top_k else original
        except (RuntimeError, ValueError):
            raise _ComparisonRejected("faiss_probe_failed") from None
        finally:
            trace["faiss_probe_seconds"] = perf_counter() - probe_started
        trace["faiss_top21"] = self._faiss_ranking(probe, probe_size)

        condition = {
            "must": [{"key": key, "match": {"value": value}} for key, value in self.scope.items()]
        }
        if self.client is None:
            with self.config.client() as client:
                rows = self._qdrant_ranking(client, vector, condition, probe_size, trace)
        else:
            rows = self._qdrant_ranking(self.client, vector, condition, probe_size, trace)
        trace["qdrant_top21"] = rows
        original_rows = trace["faiss_top20"]
        compared = rows[:top_k]
        trace["ordered_parity"] = [row["chunk_id"] for row in compared] == [
            row["chunk_id"] for row in original_rows
        ]

        for backend, ranking in (
            ("faiss_original", original_rows),
            ("faiss_probe", trace["faiss_top21"]),
            ("qdrant", rows),
        ):
            trace["ambiguity"].extend(self._ambiguities(backend, ranking))
        if trace["ambiguity"]:
            first = trace["ambiguity"][0]
            raise _ComparisonRejected(f"{first['kind']}_{first['location']}")

        trace["rank_comparison_eligible"] = True
        if not trace["ordered_parity"]:
            raise _ComparisonRejected("ordered_chunk_mismatch")
        trace["max_score_delta"] = max(
            abs(left["score"] - right["score"])
            for left, right in zip(original_rows, compared, strict=True)
        )
        if trace["max_score_delta"] > self.config.epsilon:
            raise _ComparisonRejected("cross_backend_score_delta")
        trace["candidate_eligible"] = True

    def _faiss_ranking(self, result, expected_size: int) -> list[dict]:
        scores, positions = result
        rows = [
            self._row(int(position), float(score), rank)
            for rank, (position, score) in enumerate(zip(positions[0], scores[0], strict=True), 1)
            if position >= 0
        ]
        if len(rows) != expected_size or len({row["position"] for row in rows}) != expected_size:
            raise _ComparisonRejected("invalid_faiss_ranking")
        return rows

    def _qdrant_ranking(
        self, client: httpx.Client, vector: list[float], condition: dict, limit: int, trace: dict
    ) -> list[dict]:
        base = f"{self.config.endpoint.rstrip('/')}/collections/{self.config.collection}/points"
        trace["qdrant_called"] = True
        started = perf_counter()
        try:
            result = self._result(client, f"{base}/count", {"filter": condition, "exact": True})
            scoped_count = result["count"]
        finally:
            trace["qdrant_count_seconds"] = perf_counter() - started
        trace["qdrant_scoped_count"] = scoped_count
        if type(scoped_count) is not int or scoped_count != len(self.chunk_ids):
            raise _ComparisonRejected("qdrant_scope_count_mismatch")

        trace["qdrant_search_called"] = True
        started = perf_counter()
        try:
            points = self._result(
                client,
                f"{base}/query",
                {
                    "query": vector,
                    "filter": condition,
                    "params": {"exact": True},
                    "limit": limit,
                    "with_payload": [*self.scope, "position", "chunk_id"],
                    "with_vector": False,
                },
            )["points"]
        finally:
            trace["qdrant_search_seconds"] = perf_counter() - started
        if not isinstance(points, list) or len(points) != limit:
            raise _ComparisonRejected("qdrant_result_count_mismatch")

        rows = []
        seen = set()
        for rank, point in enumerate(points, 1):
            if not isinstance(point, dict) or not isinstance(payload := point.get("payload"), dict):
                raise _ComparisonRejected("invalid_qdrant_response")
            if any(payload.get(key) != value for key, value in self.scope.items()):
                raise _ComparisonRejected("qdrant_scope_mismatch")
            position = payload["position"]
            if (
                type(position) is not int
                or position in seen
                or not 0 <= position < len(self.chunk_ids)
            ):
                raise _ComparisonRejected("invalid_qdrant_position")
            seen.add(position)
            if payload["chunk_id"] != self.chunk_ids[position] or point["id"] != point_id(
                **self.scope, position=position
            ):
                raise _ComparisonRejected("qdrant_chunk_identity_mismatch")
            if type(point["score"]) not in (float, int):
                raise _ComparisonRejected("invalid_qdrant_score")
            row = self._row(position, float(point["score"]), rank)
            if rows and row["score"] > rows[-1]["score"]:
                raise _ComparisonRejected("invalid_qdrant_score_order")
            rows.append(row)
        return rows

    @staticmethod
    def _result(client: httpx.Client, url: str, payload: dict) -> dict:
        response = client.post(url, json=payload)
        response.raise_for_status()
        body = response.json()
        if (
            not isinstance(body, dict)
            or body.get("status") != "ok"
            or not isinstance(body.get("result"), dict)
        ):
            raise _ComparisonRejected("invalid_qdrant_response")
        return body["result"]

    def _row(self, position: int, score: float, rank: int) -> dict:
        if not (0 <= position < len(self.chunk_ids) and math.isfinite(score)):
            raise _ComparisonRejected("invalid_ranked_point")
        return {
            "rank": rank, "position": position, "score": score, "chunk_id": self.chunk_ids[position]
        }

    def _ambiguities(self, backend: str, rows: list[dict]) -> list[dict]:
        findings = []
        for left, right in zip(rows, rows[1:], strict=False):
            gap = abs(left["score"] - right["score"])
            if gap <= self.config.epsilon:
                findings.append({
                    "backend": backend,
                    "kind": "tie" if gap == 0 else "near_tie",
                    "location": "boundary" if left["rank"] == TARGET_K else "internal",
                    "ranks": [left["rank"], right["rank"]],
                    "gap": gap,
                })
        return findings
