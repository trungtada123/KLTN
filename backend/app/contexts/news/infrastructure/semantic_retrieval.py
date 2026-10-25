"""Opt-in local dense/hybrid retrieval. Every ranker receives time-filtered candidates.

Models are loaded from the local cache only unless a research CLI explicitly
permits a download. This module never treats a relevance score as fact confidence.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from functools import lru_cache
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

import httpx
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.news.infrastructure.retrieval import BM25Retriever


class Encoder(Protocol):
    def encode(self, texts: list[str]) -> list[list[float]]: ...


@lru_cache(maxsize=2)
def _sentence_model(name: str, device: str, allow_download: bool):
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(name, device=device, local_files_only=not allow_download)


class LocalEncoder:
    def __init__(
        self, model: str = "BAAI/bge-m3", device: str = "cpu", *, allow_download: bool = False
    ):
        self.name, self.device, self.allow_download = model, device, allow_download

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = _sentence_model(self.name, self.device, self.allow_download)
        return model.encode(
            texts, batch_size=2, normalize_embeddings=True, show_progress_bar=False
        ).tolist()


class DenseRetriever:
    def __init__(self, encoder: Encoder):
        self.encoder = encoder
        self._cache: dict[str, list[float]] = {}

    def rank(self, query: NewsQuery, documents: Sequence[NewsDocument]) -> list[NewsDocument]:
        if not documents:
            return []
        keys = {
            doc.id: hashlib.sha256((doc.title + doc.content_hash).encode()).hexdigest()
            for doc in documents
        }
        missing = [doc for doc in documents if keys[doc.id] not in self._cache]
        vectors = self.encoder.encode([f"{doc.title}\n{doc.text}" for doc in missing])
        if len(vectors) != len(missing):
            raise ValueError("encoder returned the wrong vector count")
        for doc, vector in zip(missing, vectors, strict=True):
            self._cache[keys[doc.id]] = vector
        q = self.encoder.encode([query.question])[0]
        scores = {}
        for doc in documents:
            vector = self._cache[keys[doc.id]]
            if len(vector) != len(q) or not vector:
                raise ValueError("embedding dimensions do not match")
            scores[doc.id] = sum(a * b for a, b in zip(vector, q, strict=True))
        return sorted(documents, key=lambda doc: (scores[doc.id], doc.id), reverse=True)


class QdrantDenseRetriever(DenseRetriever):
    """Index local embeddings, then restrict search to eligible immutable IDs."""

    def __init__(self, encoder: Encoder, url: str, fingerprint: str):
        super().__init__(encoder)
        self.url = url.rstrip("/")
        self.collection = "news_dense_" + hashlib.sha256(fingerprint.encode()).hexdigest()[:16]
        self.indexed: set[str] = set()

    def rank(self, query: NewsQuery, documents: Sequence[NewsDocument]) -> list[NewsDocument]:
        if not documents:
            return []
        local = super().rank(query, documents)

        def point_id(doc):
            return str(uuid5(NAMESPACE_URL, doc.id + doc.content_hash))

        with httpx.Client(base_url=self.url, timeout=8, trust_env=False) as client:
            response = client.get(f"/collections/{self.collection}")
            if response.status_code == 404:
                vector = next(iter(self._cache.values()))
                client.put(
                    f"/collections/{self.collection}",
                    json={"vectors": {"size": len(vector), "distance": "Cosine"}},
                ).raise_for_status()
            else:
                response.raise_for_status()
            points = []
            for doc in documents:
                if point_id(doc) not in self.indexed:
                    key = hashlib.sha256((doc.title + doc.content_hash).encode()).hexdigest()
                    points.append(
                        {
                            "id": point_id(doc),
                            "vector": self._cache[key],
                            "payload": {
                                "document_id": doc.id,
                                "available_at": doc.available_at.isoformat(),
                                "content_hash": doc.content_hash,
                            },
                        }
                    )
            if points:
                client.put(
                    f"/collections/{self.collection}/points",
                    params={"wait": "true"},
                    json={"points": points},
                ).raise_for_status()
                self.indexed.update(item["id"] for item in points)
            response = client.post(
                f"/collections/{self.collection}/points/query",
                json={
                    "query": self.encoder.encode([query.question])[0],
                    "filter": {"must": [{"has_id": [point_id(doc) for doc in documents]}]},
                    "limit": len(documents),
                    "with_payload": True,
                },
            )
            response.raise_for_status()
            result = response.json()["result"]["points"]
        by_id = {doc.id: doc for doc in documents}
        ordered = [
            by_id[item["payload"]["document_id"]]
            for item in result
            if item["payload"]["document_id"] in by_id
        ]
        seen = {doc.id for doc in ordered}
        return ordered + [doc for doc in local if doc.id not in seen]


class HybridRetriever:
    def __init__(self, dense: DenseRetriever, *, rrf_k: int = 60):
        self.dense, self.lexical, self.rrf_k = dense, BM25Retriever(), rrf_k

    def rank(self, query: NewsQuery, documents: Sequence[NewsDocument]) -> list[NewsDocument]:
        ranks = [self.lexical.rank(query, documents), self.dense.rank(query, documents)]
        scores: dict[str, float] = {}
        for ordered in ranks:
            for index, doc in enumerate(ordered, start=1):
                scores[doc.id] = scores.get(doc.id, 0) + 1 / (self.rrf_k + index)
        return sorted(documents, key=lambda doc: (-scores[doc.id], doc.id))


class RerankedRetriever:
    def __init__(
        self,
        base: HybridRetriever,
        model: str = "BAAI/bge-reranker-v2-m3",
        device: str = "cpu",
        *,
        allow_download: bool = False,
    ):
        self.base, self.name, self.device = base, model, device
        self.allow_download = allow_download
        self._model = None

    def rank(self, query: NewsQuery, documents: Sequence[NewsDocument]) -> list[NewsDocument]:
        ranked = self.base.rank(query, documents)
        if not ranked:
            return []
        if self._model is None:
            from sentence_transformers import CrossEncoder

            self._model = CrossEncoder(
                self.name,
                device=self.device,
                local_files_only=not self.allow_download,
                max_length=512,
            )
        candidates, rest = ranked[:24], ranked[24:]
        scores = self._model.predict(
            [(query.question, f"{doc.title}\n{doc.text}") for doc in candidates],
            batch_size=2,
            show_progress_bar=False,
        )
        ordered = sorted(
            zip(scores, candidates, strict=True), key=lambda item: (-float(item[0]), item[1].id)
        )
        return [doc for _, doc in ordered] + rest


class SafeFallbackRanker:
    """An optional model failure is visible; lexical ranking can still return evidence."""

    def __init__(self, ranker):
        self.ranker = ranker
        self.warnings: list[str] = []

    def rank(self, query: NewsQuery, documents: Sequence[NewsDocument]) -> list[NewsDocument]:
        try:
            return list(self.ranker.rank(query, documents))
        except (ImportError, OSError, RuntimeError, ValueError, httpx.HTTPError):
            self.warnings.append("news_semantic_model_unavailable_using_bm25")
            return BM25Retriever().rank(query, documents)


def make_ranker(
    method: str,
    *,
    model: str = "BAAI/bge-m3",
    reranker: str = "BAAI/bge-reranker-v2-m3",
    device: str = "cpu",
    allow_download: bool = False,
    qdrant_url: str = "",
):
    if method == "bm25":
        return BM25Retriever()
    encoder = LocalEncoder(model, device, allow_download=allow_download)
    dense = (
        QdrantDenseRetriever(encoder, qdrant_url, model) if qdrant_url else DenseRetriever(encoder)
    )
    if method == "dense":
        return dense
    hybrid = HybridRetriever(dense)
    if method == "hybrid":
        return hybrid
    if method == "hybrid_reranker":
        return RerankedRetriever(hybrid, reranker, device, allow_download=allow_download)
    raise ValueError("Unknown news retrieval method")
