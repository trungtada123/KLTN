"""Checks on the exact bytes admitted to the News-only S3 bucket."""

import json
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace

import pytest
from app.contexts.news.domain.models import content_sha256
from app.contexts.news.infrastructure.models import SourceDocumentRecord
from app.contexts.news.infrastructure.sync_objects import NewsObjectStore, object_key

pytest.importorskip("boto3")
ClientError = pytest.importorskip("botocore.exceptions").ClientError


def _error(code, status):
    return ClientError(
        {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "S3"
    )


class Store:
    def __init__(self):
        self.objects = {}
        self.writes = []
        self.ready = False
        self.abort = False
        self.race = None

    def head_bucket(self, *, Bucket):
        if not self.ready:
            raise _error("404", 404)

    def create_bucket(self, *, Bucket):
        assert Bucket == "articles"
        assert not self.ready
        self.ready = True

    def get_object(self, *, Key, Bucket):
        if Key not in self.objects:
            raise _error("NoSuchKey", 404)
        body = self.objects[Key]
        return {"Body": BytesIO(body), "ContentLength": len(body)}

    def put_object(self, *, Key, Body, ContentType, ContentLength, IfNoneMatch, Bucket):
        assert Bucket == "articles" and Key not in self.objects
        assert IfNoneMatch == "*" and len(Body) == ContentLength
        if self.abort and Key.endswith(".json"):
            raise TimeoutError("simulated outage after text write")
        if self.race is not None and Key.endswith(".txt"):
            self.objects[Key] = self.race
            raise _error("PreconditionFailed", 412)
        self.writes.append(Key)
        self.objects[Key] = Body


@pytest.fixture
def store():
    return NewsObjectStore(Store(), "articles")


def _item(*, text="Đoạn 1.\r\nĐoạn 2.", primary=False, retention="excerpt", tag="old"):
    stamp = datetime(2026, 12, 10, 12, tzinfo=UTC)
    url = "https://fpt.com/vn/cong-bo" if primary else "https://vnexpress.net/news-1.html"
    row = SourceDocumentRecord(
        id=tag,
        source_id="fpt" if primary else "vnexpress",
        canonical_url=url,
        title="Tin thử",
        author="Tác giả",
        original_url=url + "?utm_source=test",
        text=text,
        content_hash=content_sha256(text),
        source_content_hash=content_sha256(tag),
        published_at=stamp,
        first_seen_at=stamp,
        ingested_at=stamp,
        available_at=stamp,
        retention=retention,
    )
    return SimpleNamespace(source=row, document_id=tag, object_key=None)


def test_immutable_news_revisions_include_only_retained_text_and_verification_inputs(store):
    store.ensure_bucket()
    store.ensure_bucket()
    first = _item(text="ể" * 2000)
    first.object_key = key = store.ensure(first)
    assert key.startswith("news/v1/vnexpress/2026/12/10/old/")
    assert store.ensure(first) == key
    assert store.verify(first) == first.source.text
    assert store.client.writes == [key, key + ".json"]
    data = json.loads(store.client.objects[key + ".json"])
    assert data["characters"] == 2000
    assert data["content_hash"] == content_sha256(store.client.objects[key].decode())
    assert data["source_content_hash"] == first.source.source_content_hash
    assert data["original_url"] == first.source.original_url
    assert data["author"] == first.source.author
    assert data["retention"] == "excerpt"
    assert "text" not in data
    # A correction outside the retained 2,000 characters still has a new version.
    second = _item(text=first.source.text, tag="new")
    assert store.ensure(second) != key
    assert store.verify(first) == first.source.text


def test_primary_full_content_and_legacy_excerpt_are_distinct(store):
    full = _item(text="Bản công bố. " * 450, primary=True, retention="full")
    full.source.published_at = None
    full.source.ingested_at = full.source.ingested_at.replace(tzinfo=None)
    assert "/2026/12/10/" in store.ensure(full)
    assert store.verify(full) == full.source.text
    legacy = _item(primary=True, tag="legacy")
    legacy.source.original_url = None
    key = store.ensure(legacy)
    metadata = json.loads(store.client.objects[key + ".json"])
    assert metadata["retention"] == "excerpt" and metadata["original_url"] is None
    assert store.verify(legacy) == legacy.source.text


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("retention", "full"),
        ("retention", "unknown"),
        ("text", " "),
        ("text", "a" * 2001),
        ("content_hash", "0" * 64),
        ("canonical_url", "https://fpt.com/incorrect"),
        ("source_content_hash", "../../old"),
    ],
)
def test_invalid_rows_never_reach_s3(store, field, invalid):
    item = _item()
    if field == "text":
        item.source.content_hash = content_sha256(invalid)
    setattr(item.source, field, invalid)
    with pytest.raises(ValueError):
        store.ensure(item)
    assert not store.client.writes


def test_resume_partial_upload_and_refuse_corrupt_evidence(store):
    item = _item()
    key = object_key(item)
    store.client.abort = True
    with pytest.raises(TimeoutError):
        store.ensure(item)
    assert store.client.writes == [key]
    store.client.abort = False
    store.ensure(item)
    assert store.client.writes == [key, key + ".json"]
    store.client.objects[key + ".json"] = b"{}"
    with pytest.raises(ValueError, match="size"):
        store.ensure(item)
    assert store.client.objects[key + ".json"] == b"{}"


def test_conditional_conflict_must_pass_readback(store):
    item = _item()
    store.client.race = item.source.text.encode()
    key = store.ensure(item)
    assert store.verify(item) == item.source.text
    item.object_key = "wrong/key"
    with pytest.raises(ValueError, match="key"):
        store.verify(item)
    item.object_key = key
    store.client.objects[key] = b"x" * len(store.client.objects[key])
    with pytest.raises(ValueError, match="SHA-256"):
        store.ensure(item)
    assert store.client.writes == [key + ".json"]


def test_access_denied_does_not_trigger_a_write(store, monkeypatch):
    def denied(**kwargs):
        raise _error("AccessDenied", 403)

    monkeypatch.setattr(store.client, "get_object", denied)
    with pytest.raises(ClientError):
        store.ensure(_item())
    assert not store.client.writes


def test_no_implicit_aws_credentials_or_endpoint():
    for endpoint in ("", "http://name:pass@localhost", "not-an-endpoint"):
        with pytest.raises(ValueError):
            NewsObjectStore.connect(
                endpoint=endpoint, bucket="articles", access_key="test", secret_key="test"
            )
    with pytest.raises(ValueError):
        NewsObjectStore.connect(
            endpoint="http://seaweed:8333", bucket="articles", access_key="", secret_key=""
        )
    store = NewsObjectStore.connect(
        endpoint="http://seaweed:8333", bucket="articles", access_key="test", secret_key="test"
    )
    assert store.client.meta.endpoint_url == "http://seaweed:8333"
    assert store.client.meta.config.s3["addressing_style"] == "path"
    store.client.close()
