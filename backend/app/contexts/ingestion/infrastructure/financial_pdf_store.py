"""Store verified financial PDFs as immutable, content-addressed S3 objects."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO

SOURCE_MANIFEST = Path("workspace/finagent_v1_1/configs/pilot_source_manifest.json")
PDF_ROOT = Path("assets/pdfs")
SHA_PATTERN = re.compile(r"[0-9a-f]{64}")
BLOCK_SIZE = 1024 * 1024


def pdf_object_key(sha256: str) -> str:
    if not isinstance(sha256, str) or not SHA_PATTERN.fullmatch(sha256):
        raise ValueError("Invalid financial PDF SHA-256")
    return f"bctc/pdfs/{sha256}.pdf"


def pdf_cache_problem(cache: Path, sha256: str) -> str | None:
    pdf = cache / PurePosixPath(pdf_object_key(sha256)).name
    try:
        if pdf.is_symlink():
            return "symbolic link"
        if not pdf.is_file():
            return "missing" if not pdf.exists() else "not a regular file"
        with pdf.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
                return "SHA-256 mismatch"
    except OSError:
        return "unreadable"
    return None


def _local_pdf(bundle: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if (
        relative.is_absolute()
        or relative.parts[:2] != ("assets", "pdfs")
        or len(relative.parts) < 3
        or ".." in relative.parts
        or any(character in name for character in "\\:")
    ):
        raise ValueError("Invalid financial release PDF path")
    path = bundle / relative
    root = bundle.resolve()
    if not path.resolve().is_relative_to(root / PDF_ROOT):
        raise ValueError("Financial release PDF path escapes its catalog")
    return path


def collect_pdf_manifest(bundle: Path, exact_index: Path) -> dict:
    """Match every exact-index PDF pin to the source manifest."""
    source_data = (bundle / SOURCE_MANIFEST).read_bytes()
    exact_data = exact_index.read_bytes()
    source_sha = hashlib.sha256(source_data).hexdigest()
    source_documents = json.loads(source_data)["documents"]
    exact = json.loads(exact_data)
    indexed_documents = exact["documents"]
    if (
        not source_documents
        or source_documents.keys() != indexed_documents.keys()
        or exact["source_manifest_sha256"] != source_sha
    ):
        raise ValueError("Financial PDF manifest and exact index do not match")
    documents = []
    for document_id, entry in sorted(source_documents.items()):
        row = indexed_documents[document_id]
        digest = entry["pdf_sha256"]
        if entry["document_id"] != document_id or digest != row["sha256"]:
            raise ValueError(f"Financial PDF pins differ for {document_id}")
        _local_pdf(bundle, row["pdf"])
        documents.append(
            {
                "document_id": document_id,
                "sha256": digest,
                "object_key": pdf_object_key(digest),
                "pdf": row["pdf"],
            }
        )
    if len({row["pdf"].casefold() for row in documents}) != len(documents):
        raise ValueError("Financial release has conflicting PDF destinations")
    return {
        "version": 1,
        "source_manifest_sha256": source_sha,
        "exact_index_sha256": hashlib.sha256(exact_data).hexdigest(),
        "documents": documents,
    }


class MinioPdfStore:
    def __init__(self, client, bucket: str, *, read_only: bool = False):
        self.client = client
        self.bucket = bucket
        self.read_only = read_only

    @classmethod
    def from_env(cls, *, read_only: bool = False) -> MinioPdfStore | None:
        endpoint = os.getenv("BCTC_MINIO_ENDPOINT_URL")
        bucket = os.getenv("BCTC_MINIO_BUCKET")
        if not (endpoint or bucket):
            return None
        prefix = "BCTC_MINIO_READ" if read_only else "BCTC_MINIO"
        access = os.getenv(f"{prefix}_ACCESS_KEY")
        secret = os.getenv(f"{prefix}_SECRET_KEY")
        if not all((endpoint, bucket, access, secret)):
            raise ValueError(f"Incomplete financial PDF store configuration ({prefix})")
        import boto3
        from botocore.config import Config

        client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access,
            aws_secret_access_key=secret,
            region_name="us-east-1",
            config=Config(
                connect_timeout=3,
                read_timeout=15,
                retries={"mode": "standard", "total_max_attempts": 2},
                s3={"addressing_style": "path"},
            ),
        )
        return cls(client, bucket, read_only=read_only)

    def _read(self, sha256: str, output: BinaryIO | None) -> dict:
        from botocore.exceptions import BotoCoreError, ClientError

        key = pdf_object_key(sha256)
        digest = hashlib.sha256()
        size = 0
        try:
            reply = self.client.get_object(Bucket=self.bucket, Key=key)
            body = reply["Body"]
            try:
                while block := body.read(BLOCK_SIZE):
                    size += len(block)
                    digest.update(block)
                    if output is not None:
                        output.write(block)
            finally:
                body.close()
        except (BotoCoreError, ClientError) as exc:
            raise OSError(f"Could not read financial PDF {key}: {type(exc).__name__}") from exc
        if size != reply["ContentLength"] or size == 0:
            raise ValueError(f"Incomplete financial PDF download: {key}")
        if digest.hexdigest() != sha256:
            raise ValueError(f"Financial PDF download failed SHA-256: {key}")
        return {"object_key": key, "sha256": sha256, "bytes": size, "get_sha256": "verified"}

    def put(self, path: Path, sha256: str) -> dict:
        from botocore.exceptions import BotoCoreError, ClientError

        if self.read_only:
            raise PermissionError("Financial PDF store was opened read-only")
        key = pdf_object_key(sha256)
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if size == 0 or hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
                raise ValueError(f"Local financial PDF differs from its SHA-256: {path.name}")
            stream.seek(0)
            reused = False
            try:
                self.client.put_object(
                    Bucket=self.bucket,
                    Key=key,
                    Body=stream,
                    ContentType="application/pdf",
                    ContentLength=size,
                    ChecksumSHA256=base64.b64encode(bytes.fromhex(sha256)).decode("ascii"),
                    IfNoneMatch="*",
                )
            except ClientError as exc:
                status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                if status not in (409, 412):
                    raise OSError(f"Could not store financial PDF {key}: HTTP {status}") from exc
                reused = True
            except BotoCoreError as exc:
                raise OSError(f"Could not store financial PDF {key}: {type(exc).__name__}") from exc
        return {**self._read(sha256, None), "put": "reused" if reused else "stored"}

    def get(self, sha256: str, destination: Path) -> dict:
        pdf_object_key(sha256)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=destination.parent, suffix=".part", delete=False
        ) as stream:
            temporary = Path(stream.name)
            try:
                receipt = self._read(sha256, stream)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                temporary.unlink(missing_ok=True)
                raise
        try:
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        return receipt

    def sync_release(self, bundle: Path, exact_index: Path) -> tuple[dict, list[dict]]:
        manifest = collect_pdf_manifest(bundle, exact_index)
        receipts = [
            {
                "document_id": row["document_id"],
                **self.put(_local_pdf(bundle, row["pdf"]), row["sha256"]),
            }
            for row in manifest["documents"]
        ]
        return manifest, receipts

    def restore_release(
        self, bundle: Path, exact_index: Path, empty_staging: Path
    ) -> tuple[Path, dict, list[dict]]:
        manifest = collect_pdf_manifest(bundle, exact_index)
        bundle = bundle.resolve()
        if empty_staging.is_symlink() or empty_staging.resolve().is_relative_to(bundle):
            raise ValueError("Financial PDF staging must be separate from the source bundle")
        empty_staging.mkdir(parents=True, exist_ok=True)
        if any(empty_staging.iterdir()):
            raise ValueError("Financial PDF staging must be empty")

        from app.contexts.financial.application.report_publication import (
            BUNDLE_MANIFEST,
            copy_pinned_bundle,
        )

        restored = empty_staging.resolve() / "bundle"
        restored.mkdir()
        bundle_manifest = json.loads((bundle / BUNDLE_MANIFEST).read_bytes())
        copy_pinned_bundle(
            bundle, restored, bundle_manifest,
            external_pdfs={row["pdf"]: row["sha256"] for row in manifest["documents"]},
        )
        receipts = [
            {
                "document_id": row["document_id"],
                **self.get(row["sha256"], _local_pdf(restored, row["pdf"])),
            }
            for row in manifest["documents"]
        ]
        return restored, manifest, receipts
