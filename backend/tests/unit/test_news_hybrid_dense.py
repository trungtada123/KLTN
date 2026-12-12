"""News hybrid read path, independent of ML packages and any live Docker services."""

import json
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from app.contexts.news.domain.models import NewsDocument, content_sha256
from app.contexts.news.infrastructure import hybrid_dense as dense
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.sync_jobs import SyncJobs
from app.contexts.news.infrastructure.sync_objects import object_key
from app.contexts.news.infrastructure.sync_vectors import DIMENSION, _point_id
from app.db.models import Base
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

VECTOR = [1.0] + [0.0] * (DIMENSION - 1)
TEXT = "Tập đoàn ký hợp đồng trị giá 300 tỷ đồng."
DIGEST = content_sha256(TEXT)
REV = content_sha256("source")
KEY = f"news/v1/cafef/2026/12/10/v1/{REV}/{DIGEST}.txt"


class Encoder:
    def __init__(self):
        self.calls = []

    def encode(self, batch):
        self.calls.append(batch)
        return [VECTOR for _ in batch]


def test_one_encoder_for_jobs_and_queries_without_wait_queue():
    encoder = Encoder()
    shared = dense.SharedEncoder(encoder)
    api = TestClient(dense.worker_app(shared, None))
    assert api.get("/ready").json()["model_version"] == dense.model_version()
    assert shared.encode(["article", "chunk"]) == [VECTOR, VECTOR]
    with shared.lock:
        assert api.post("/embed", json={"query": "busy"}).status_code == 503
    for text in ("ký hợp đồng", "giá trị"):
        assert api.post("/embed", json={"query": text}).json()["vector"] == VECTOR
    assert api.post("/embed", json={"query": " "}).status_code == 422
    assert api.post("/embed", json={"query": "a" * 2001}).status_code == 422
    assert encoder.calls == [["article", "chunk"], ["ký hợp đồng"], ["giá trị"]]


def test_source_keys_ready_before_embedding_and_scoped_to_requested_revisions():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    now = datetime(2026, 12, 10, tzinfo=UTC)
    article = NewsDocument(
        id="v1",
        source_id="cafef",
        source_name="CafeF",
        source_type="media",
        canonical_url="https://cafef.vn/business.chn",
        title="Tin doanh nghiệp",
        text=TEXT,
        published_at=now,
        ingested_at=now,
        available_at=now,
        first_seen_at=now,
        source_content_hash=REV,
        retention="excerpt",
    )
    with factory.begin() as session:
        SqlAlchemyNewsRepository(session).save_documents([article])
    jobs = SyncJobs(factory, dense.model_version())
    jobs.backfill()
    item = jobs.claim()
    assert item and object_key(item) == KEY
    with factory() as session:
        assert dense.source_keys(session, ["v1"]) == {}
    jobs.mark_stored(item, KEY)
    with factory() as session:
        assert dense.source_keys(session, []) == {}
        assert dense.source_keys(session, ["v2"]) == {}
        assert dense.source_keys(session, ["v1"]) == {"v1": (KEY, DIGEST)}
    engine.dispose()


def test_worker_sources_reject_wrong_key_hash_or_outage():
    requests = []

    def get_object(*, Bucket, Key):
        assert Bucket == "archive" and Key == KEY
        requests.append(Key)
        data = TEXT.encode()
        if len(requests) == 2:
            data = data[:-1] + b"!"
        if len(requests) == 3:
            raise TimeoutError
        return {"Body": BytesIO(data), "ContentLength": len(data)}

    store = SimpleNamespace(bucket="archive", client=SimpleNamespace(get_object=get_object))
    api = TestClient(dense.worker_app(dense.SharedEncoder(Encoder()), store))
    body = {
        "other": ["some-other-bucket/file.txt", DIGEST],
        "mismatch": [KEY, REV],
        "ok": [KEY, DIGEST],
        "wrong": [KEY, DIGEST],
        "down": [KEY, DIGEST],
    }
    assert api.post("/sources", json=body).json() == {"ok": TEXT}
    assert requests == [KEY] * 3


def test_api_only_accepts_exact_hashed_text_and_requests_selected_keys(monkeypatch):
    def post(self, url, *, json):
        assert url.endswith("/sources") and set(json) == {"v1", "v2"}
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"v1": TEXT, "v2": "incorrect", "v3": TEXT},
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    assert dense.read_sources({"v1": (KEY, DIGEST), "v2": (KEY, DIGEST)}) == {"v1": TEXT}
    assert dense.read_sources({}) == {}


def _group(kind, doc_id="v1", score=0.8):
    idx = 2 if kind == "chunk" else None
    return {
        "id": doc_id,
        "hits": [
            {
                "id": _point_id(dense.model_version(), doc_id, kind, idx or 0),
                "score": score,
                "payload": {
                    "document_id": doc_id,
                    "model_version": dense.model_version(),
                    "document_version": REV,
                    "content_hash": DIGEST,
                    "kind": kind,
                    "chunk_id": idx,
                    "char_start": 500 if idx else 0,
                    "char_end": 550 if idx else 450,
                },
            }
        ],
    }


def _mock(monkeypatch, route):
    monkeypatch.setenv("NEWS_VECTOR_KEY", "test")
    monkeypatch.setenv("NEWS_VECTOR_URL", "http://private-index")
    monkeypatch.setenv("NEWS_VECTOR_COLLECTION", "news_test")
    monkeypatch.setenv("NEWS_QUERY_EMBED_URL", "http://private-encoder")
    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(route), **kw)
    )


def test_query_once_both_levels_grouped_before_limit(monkeypatch):
    allowed = {f"v{i}": (DIGEST, REV) for i in range(100)}
    calls = []

    def route(request):
        body = json.loads(request.content)
        assert request.method == "POST"
        if request.url.path == "/embed":
            assert body == {"query": "hợp đồng"} and "api-key" not in request.headers
            calls.append("embed")
            return httpx.Response(
                200, json={"vector": VECTOR, "model_version": dense.model_version()}
            )
        assert request.url.path == "/collections/news_test/points/query/groups"
        assert request.headers["api-key"] == "test"
        assert body["group_by"] == "document_id" and body["group_size"] == 1
        assert body["limit"] == 2 and body["query"] == VECTOR
        filters = {f["key"]: f["match"] for f in body["filter"]["must"]}
        assert filters["document_id"]["any"] == list(allowed)
        assert filters["model_version"]["value"] == dense.model_version()
        kind = filters["kind"]["value"]
        calls.append(kind)
        groups = [_group(kind, "v88", 0.73), _group(kind, "v1", 0.8 if kind == "article" else 0.5)]
        return httpx.Response(200, json={"result": {"groups": groups}})

    _mock(monkeypatch, route)
    assert dense.search_dense("hợp đồng", {}) == []
    assert dense.search_dense("hợp đồng", allowed, limit=2) == [
        dense.DenseHit("v1", 500, 550, 0.8),
        dense.DenseHit("v88", 500, 550, 0.73),
    ]
    assert calls == ["embed", "article", "chunk"]


@pytest.mark.parametrize(
    "failure",
    [
        "timeout",
        "qdrant",
        "profile",
        "empty",
        "outside",
        "document_version",
        "content_hash",
        "point_id",
        "model_version",
        "offset",
        "score",
        "malformed",
    ],
)
def test_bad_revision_or_index_is_never_trusted(monkeypatch, failure):
    def route(request):
        if request.url.path == "/embed":
            if failure == "timeout":
                raise httpx.ReadTimeout("busy")
            version = "old" if failure == "profile" else dense.model_version()
            return httpx.Response(200, json={"vector": VECTOR, "model_version": version})
        if failure == "qdrant":
            return httpx.Response(503)
        kind = json.loads(request.content)["filter"]["must"][-1]["match"]["value"]
        group = _group(kind, "v2" if failure == "outside" else "v1")
        point = group["hits"][0]
        if failure in ("document_version", "content_hash", "model_version"):
            point["payload"][failure] = "stale"
        if failure == "point_id":
            point["id"] = "wrong"
        if failure == "score":
            point["score"] = "nan"
        if failure == "offset":
            point["payload"]["char_start"] = -1
        if failure == "malformed":
            group["hits"] = []
        return httpx.Response(
            200, json={"result": {"groups": [] if failure == "empty" else [group]}}
        )

    _mock(monkeypatch, route)
    with pytest.raises(dense.DenseUnavailable):
        dense.search_dense("hợp đồng", {"v1": (DIGEST, REV)})
    if failure == "qdrant":
        assert dense.read_sources({"v1": (KEY, DIGEST)}) == {}


def test_incomplete_small_scope_requires_fallback(monkeypatch):
    def route(request):
        if request.url.path == "/embed":
            return httpx.Response(
                200, json={"vector": VECTOR, "model_version": dense.model_version()}
            )
        return httpx.Response(200, json={"result": {"groups": [_group("article")]}})

    _mock(monkeypatch, route)
    with pytest.raises(dense.DenseUnavailable, match="Missing article"):
        dense.search_dense("hợp đồng", {"v1": (DIGEST, REV), "v2": (DIGEST, REV)})
