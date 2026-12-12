"""Standalone News index contract tests. No network or model download."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from app.contexts.news.domain.models import content_sha256
from app.contexts.news.infrastructure.sync_vectors import DIMENSION, NewsVectors, chunk_spans


def item(text="Một văn bản thử nghiệm.", revision="v1", model="m1"):
    article = SimpleNamespace(
        source_id="fpt",
        published_at=datetime(2026, 12, 10, tzinfo=UTC),
        available_at=datetime(2026, 12, 11, tzinfo=UTC),
        title="Dữ liệu thử",
        text=text,
        content_hash=content_sha256(text),
        source_content_hash=content_sha256(text + revision),
        retention="full",
    )
    return SimpleNamespace(
        source=article,
        document_id=revision,
        annotations={"tickers": ["FPT"]},
        model_version=model,
        chunk_count=None,
    )


class Encoder:
    def __init__(self):
        self.calls = []

    def encode(self, texts):
        self.calls.append(texts)
        return [[1.0] + [0.0] * (DIMENSION - 1) for _ in texts]


class Qdrant:
    def __init__(self):
        self.config = None
        self.storage = {}
        self.writes = 0
        self.fail_write = 0
        self.ignore = False

    def __call__(self, request):
        assert request.headers["api-key"] == "test"
        path = request.url.path.removeprefix("/collections/news_test")
        body = json.loads(request.content) if request.content else None
        if not path and request.method == "GET":
            if not self.config:
                return httpx.Response(404)
            return httpx.Response(200, json={"result": {"config": {"params": self.config}}})
        if not path and request.method == "PUT":
            self.config = body
            return httpx.Response(200)
        assert self.config
        if path == "/points/query":
            assert body["filter"]["must"] == [{"key": "model_version", "match": {"value": "m1"}}]
            assert len(body["query"]) == DIMENSION
            return httpx.Response(
                200, json={"result": {"points": list(self.storage.values())[: body["limit"]]}}
            )
        if path == "/points" and request.method == "PUT":
            assert request.url.params["wait"] == "true"
            self.writes += 1
            if self.writes == self.fail_write:
                raise httpx.ReadTimeout("interrupted")
            if not self.ignore:
                self.storage.update({point["id"]: point for point in body["points"]})
            return httpx.Response(200)
        assert path == "/points" and request.method == "POST"
        assert body["with_vector"] and body["with_payload"]
        points = [self.storage[i] for i in body["ids"] if i in self.storage]
        return httpx.Response(200, json={"result": points})


@pytest.fixture
def vectors():
    service = Qdrant()
    encoder = Encoder()
    db = NewsVectors(
        "http://qdrant",
        "news_test",
        "m1",
        encoder,
        batch_size=2,
        api_key="test",
        transport=httpx.MockTransport(service),
    )
    db.ensure_collection()
    try:
        yield db, service, encoder
    finally:
        db.close()


def test_sentence_overlap_and_offsets_across_paragraphs():
    first = "A" * 780 + "."
    overlap = "Dữ liệu về mức giảm 2. 500 đồng."
    last = "Tin cuối " * 46 + "kết thúc."
    text = f" \t{first} {overlap}\n\n{last}\n "
    spans = list(chunk_spans(text))
    assert [text[a:b] for a, b in spans] == [first + " " + overlap, overlap + "\n\n" + last]


@pytest.mark.parametrize(
    "text", ["Đ" * 4500, "thông tin " * 1234, "Lời đầu. " + "ý" * 1300 + ". Kết."]
)
def test_long_passages_are_covered_without_truncation(text):
    end = 0
    for a, b in chunk_spans(text):
        assert 0 < b - a <= 1000
        assert end < b
        assert not text[end:a].strip()
        end = b
    assert not text[end:].strip()


def test_article_and_linked_passages_without_copying_text(vectors):
    db, service, encoder = vectors
    document = item("Dữ liệu rất dài. " * 235 + "Kiểm tra thông tin cuối.")
    n = db.sync(document, ["FPT Corporation"])
    assert n > 1 and len(service.storage) == n + 1
    assert all(len(batch) <= 2 for batch in encoder.calls)
    assert encoder.calls[0][0].startswith("Dữ liệu thử\nDữ liệu rất dài")
    assert encoder.calls[-1][-1].endswith("Kiểm tra thông tin cuối.")
    for point in service.storage.values():
        payload = point["payload"]
        assert payload["companies"] == ["FPT Corporation"]
        assert payload["tickers"] == ["FPT"]
        assert payload["document_version"] == document.source.source_content_hash
        assert payload["document_id"] == document.document_id
        assert payload["content_hash"] == document.source.content_hash
        assert payload["available_at"] == "2026-12-11T00:00:00+00:00"
        assert payload["published_at"] == "2026-12-10T00:00:00+00:00"
        assert "text" not in payload and "title" not in payload
        if payload["kind"] == "chunk":
            assert payload["chunk_id"] >= 0
            excerpt = document.source.text[payload["char_start"] : payload["char_end"]]
            assert payload["input_hash"] == content_sha256(excerpt)
    assert len(db.query("Dữ liệu", limit=1)) == 1


def test_retry_after_interruption_only_embeds_remaining_batches(vectors):
    db, service, encoder = vectors
    document = item("Thông tin tuyển dụng. " * 200)
    service.fail_write = 2
    with pytest.raises(httpx.ReadTimeout):
        db.sync(document)
    assert len(service.storage) == 2
    assert not db.verify(document)
    encoder.calls.clear()
    chunks = db.sync(document)
    assert sum(map(len, encoder.calls)) == chunks - 1
    assert db.verify(document)
    encoder.calls.clear()
    db.sync(document)
    db.sync(document, ["Company"])
    assert db.verify(document, ["Company"])
    assert encoder.calls == []
    assert len(service.storage) == chunks + 1


def test_distinct_revisions_and_model_pins_coexist(vectors):
    db, service, encoder = vectors
    first = item()
    db.sync(first)
    old = set(service.storage)
    db.sync(item("Bài được cập nhật.", revision="v2"))
    assert old.issubset(service.storage) and len(service.storage) == 4
    assert db.verify(first)
    new = item(model="m2")
    with pytest.raises(ValueError, match="model revision"):
        db.sync(new)
    db.model_version = "m2"
    db.sync(new)
    assert len(service.storage) == 6


def test_repair_changed_vector_or_missing_point_and_detect_bad_count(vectors):
    db, service, encoder = vectors
    doc = item()
    db.sync(doc)
    encoder.calls.clear()
    first, second = service.storage.values()
    first["vector"][:2] = [0, 1]
    assert not db.verify(doc)
    db.sync(doc)
    assert len(encoder.calls[0]) == 1 and db.verify(doc)
    del service.storage[second["id"]]
    assert not db.verify(doc)
    db.sync(doc)
    assert len(encoder.calls[-1]) == 1 and db.verify(doc)
    doc.chunk_count = 42
    assert not db.verify(doc)


def test_write_not_acknowledged_until_confirmed(vectors):
    db, service, _ = vectors
    service.ignore = True
    with pytest.raises(ValueError, match="verification failed"):
        db.sync(item())


def test_reject_wrong_config_and_prevent_writes_to_other_collection(vectors):
    db, service, encoder = vectors
    with pytest.raises(ValueError, match="dedicated"):
        NewsVectors("http://qdrant", "bctc", "m1", encoder)
    service.config["vectors"]["distance"] = "Cosine"
    with pytest.raises(ValueError, match="Incompatible"):
        db.ensure_collection()
    assert not service.storage


@pytest.mark.parametrize("bad", ["empty", "tamper", "media", "oversize"])
def test_reject_unverified_content_before_embedding(vectors, bad):
    db, service, encoder = vectors
    doc = item("A" * 2001 if bad == "oversize" else "Test")
    if bad == "empty":
        doc = item("   ")
    elif bad == "tamper":
        doc.source.content_hash = "bad"
    else:
        doc.source.source_id = "vnexpress"
        if bad == "oversize":
            doc.source.retention = "excerpt"
    with pytest.raises(ValueError):
        db.sync(doc)
    assert encoder.calls == [] and not service.storage


def test_metadata_revision_can_reuse_only_identical_inputs(vectors):
    db, service, encoder = vectors
    first = item()
    db.sync(first)
    encoder.calls.clear()
    second = item(revision="v2")
    second.related_revision = first.document_id
    heartbeat = []
    db.sync(second, heartbeat=lambda: heartbeat.append(True))
    assert heartbeat and not encoder.calls
    assert len(service.storage) == 4 and db.verify(second)
    third = item(revision="v3")
    third.source.title = "Tiêu đề khác"
    third.related_revision = first.document_id
    db.sync(third)
    assert len(encoder.calls) == 1 and len(encoder.calls[0]) == 1
    assert encoder.calls[0][0].startswith(third.source.title)
