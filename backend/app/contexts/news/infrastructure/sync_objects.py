"""Mirror immutable, retention-approved News revisions to an internal S3 endpoint."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from app.contexts.news.infrastructure.artifacts import MAX_PUBLISHER_EXCERPT_CHARS, canonical_json
from app.contexts.news.infrastructure.sources import canonicalize_url, source_for_url

if TYPE_CHECKING:
    from app.contexts.news.infrastructure.sync_jobs import SyncItem


def _utc(stamp: datetime) -> datetime:
    # SQLite returns the UTC values stored by the repository without tzinfo.
    return stamp.astimezone(UTC) if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def object_key(item: SyncItem) -> str:
    """Source hash distinguishes corrections even when the retained excerpt is unchanged."""
    row = item.source
    if row.id != item.document_id or not re.fullmatch(r"[a-zA-Z0-9_-]+", row.source_id):
        raise ValueError("News revision identity mismatch")
    if not all(
        re.fullmatch("[0-9a-f]{64}", h) for h in (row.content_hash, row.source_content_hash)
    ):
        raise ValueError("Invalid News content digest")
    identity = row.id
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", identity):
        identity = "sha256-" + hashlib.sha256(identity.encode()).hexdigest()
    date = _utc(row.published_at or row.ingested_at)
    return (
        f"news/v1/{row.source_id}/{date:%Y/%m/%d}/{identity}/"
        f"{row.source_content_hash}/{row.content_hash}.txt"
    )


def _objects(item: SyncItem) -> tuple[str, bytes, bytes]:
    row = item.source
    key = object_key(item)
    source = source_for_url(row.canonical_url)
    if source.id != row.source_id or canonicalize_url(row.canonical_url) != row.canonical_url:
        raise ValueError("News URL does not match the registered publisher")
    if row.retention == "excerpt":
        if len(row.text) > MAX_PUBLISHER_EXCERPT_CHARS:
            raise ValueError("News excerpt exceeds the retention limit")
    elif (
        row.retention != "full" or source.source_type != "primary" or not source.full_text_retention
    ):
        raise ValueError("Full News retention is not permitted for this source")
    content = row.text.encode("utf-8")
    if not row.text.strip() or hashlib.sha256(content).hexdigest() != row.content_hash:
        raise ValueError("Empty or corrupt retained News text")
    # Mirror exactly what survived ingestion. Do not infer completeness of a
    # legacy capture from today's source policy or fetch an updated web page.
    evidence = {
        "schema": 1,
        "document_id": row.id,
        "source_id": row.source_id,
        "canonical_url": row.canonical_url,
        "original_url": getattr(row, "original_url", None),
        "title": row.title,
        "author": getattr(row, "author", None),
        "retention": row.retention,
        "source_content_hash": row.source_content_hash,
        "content_hash": row.content_hash,
        "characters": len(row.text),
        "encoding": "utf-8",
        "object_key": key,
    }
    for field in ("published_at", "updated_at", "first_seen_at", "ingested_at", "available_at"):
        stamp = getattr(row, field)
        evidence[field] = _utc(stamp).isoformat() if stamp is not None else None
    return key, content, canonical_json(evidence).encode("utf-8")


class NewsObjectStore:
    """No AWS credential discovery or downloads from a publisher in the sync worker."""

    def __init__(self, client, bucket: str):
        self.client = client
        self.bucket = bucket

    @classmethod
    def connect(
        cls, *, endpoint: str, bucket: str, access_key: str, secret_key: str
    ) -> NewsObjectStore:
        import boto3
        from botocore.config import Config

        if not all(v and v.strip() for v in (endpoint, bucket, access_key, secret_key)):
            raise ValueError("Missing News object storage configuration")
        url = urlsplit(endpoint)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
        ):
            raise ValueError("Invalid News object store endpoint")
        client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name="us-east-1",
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=3,
                read_timeout=12,
                retries={"mode": "standard", "total_max_attempts": 2},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )
        return cls(client, bucket)

    def ensure_bucket(self) -> None:
        from botocore.exceptions import ClientError

        try:
            self.client.head_bucket(Bucket=self.bucket)
            return
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in {"404", "NoSuchBucket", "NotFound"}:
                raise
        try:
            self.client.create_bucket(Bucket=self.bucket)
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in {
                "BucketAlreadyOwnedByYou",
                "BucketAlreadyExists",
            }:
                raise
        self.client.head_bucket(Bucket=self.bucket)

    def _read(self, key: str, expected: bytes) -> bytes:
        reply = self.client.get_object(Bucket=self.bucket, Key=key)
        stream = reply["Body"]
        try:
            if reply["ContentLength"] != len(expected):
                raise ValueError("News object size mismatch")
            data = stream.read(len(expected) + 1)
        finally:
            stream.close()
        if hashlib.sha256(data).digest() != hashlib.sha256(expected).digest():
            raise ValueError("News object SHA-256 mismatch")
        return data

    def _ensure(self, key: str, body: bytes, content_type: str) -> None:
        from botocore.exceptions import ClientError

        try:
            self._read(key, body)
            return
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in {"404", "NoSuchKey", "NotFound"}:
                raise
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                ContentType=content_type,
                ContentLength=len(body),
                IfNoneMatch="*",
            )
        except ClientError as exc:
            if exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") not in {409, 412}:
                raise
        # Never mark a write successful on a PUT response or ETag alone.
        self._read(key, body)

    def ensure(self, item: SyncItem) -> str:
        """Resume a half-written pair without replacing an existing object."""
        key, content, metadata = _objects(item)
        self._ensure(key, content, "text/plain; charset=utf-8")
        self._ensure(key + ".json", metadata, "application/json")
        return key

    def verify(self, item: SyncItem) -> str:
        """Read and verify both objects. Do not repair during a read-only audit."""
        key, content, metadata = _objects(item)
        if item.object_key is not None and item.object_key != key:
            raise ValueError("Recorded News object key mismatch")
        self._read(key + ".json", metadata)
        return self._read(key, content).decode("utf-8")
