import hashlib
import io
import json

import pytest
from app.contexts.ingestion.infrastructure.financial_pdf_store import (
    SOURCE_MANIFEST,
    MinioPdfStore,
    collect_pdf_manifest,
    pdf_object_key,
)
from botocore.exceptions import ClientError


def sha(data):
    return hashlib.sha256(data).hexdigest()


class S3:
    def __init__(self):
        self.objects = {}
        self.calls = []
        self.incomplete = None

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch, **options):
        self.calls.append(("put", Key))
        assert IfNoneMatch == "*"
        if Key in self.objects:
            raise ClientError({"ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject")
        self.objects[Key] = Body.read()

    def get_object(self, *, Bucket, Key):
        self.calls.append(("get", Key))
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        body = self.objects[Key]
        return {
            "Body": io.BytesIO(body[:-1] if Key == self.incomplete else body),
            "ContentLength": len(body),
        }


def release(tmp_path):
    bundle = tmp_path / "prior" / "bundle"
    source = bundle / SOURCE_MANIFEST
    source.parent.mkdir(parents=True)
    index = tmp_path / "prior" / "exact-lookup.json"
    data = {"inherited": b"%PDF-inherited", "revised": b"%PDF-revised"}
    documents = {}
    rows = {}
    files = []
    for document_id, pdf in data.items():
        pdf_path = f"assets/pdfs/{document_id}.pdf"
        local = bundle / pdf_path
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(pdf)
        documents[document_id] = {"document_id": document_id, "pdf_sha256": sha(pdf)}
        rows[document_id] = {"pdf": pdf_path, "sha256": sha(pdf)}
        files.append({"path": pdf_path, "sha256": sha(pdf), "size_bytes": len(pdf)})
    source.write_text(json.dumps({"documents": documents}), encoding="utf-8")
    index.write_text(json.dumps({
        "source_manifest_sha256": sha(source.read_bytes()), "documents": rows,
    }), encoding="utf-8")
    files.append({
        "path": SOURCE_MANIFEST.as_posix(), "sha256": sha(source.read_bytes()),
        "size_bytes": source.stat().st_size,
    })
    (bundle / "BUNDLE_MANIFEST.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    (bundle / ".env").write_text("LOCAL_MODE=test", encoding="utf-8")
    return bundle, index, data


def test_financial_pdf_minio_sync_and_restore_are_separate(tmp_path):
    bundle, index, data = release(tmp_path)
    client = S3()
    writer = MinioPdfStore(client, "bctc")
    manifest, first = writer.sync_release(bundle, index)
    assert [r["put"] for r in first] == ["stored", "stored"]
    assert [r["put"] for r in writer.sync_release(bundle, index)[1]] == ["reused", "reused"]
    assert [row["document_id"] for row in manifest["documents"]] == ["inherited", "revised"]

    client.calls.clear()
    (bundle / "assets/pdfs/inherited.pdf").unlink()
    reader = MinioPdfStore(client, "bctc", read_only=True)
    restored, inventory, receipts = reader.restore_release(bundle, index, tmp_path / "new")
    assert inventory == manifest
    assert [r["get_sha256"] for r in receipts] == ["verified", "verified"]
    assert all(method == "get" for method, _ in client.calls)
    assert not (restored / ".env").exists()
    for document_id, pdf in data.items():
        assert (restored / f"assets/pdfs/{document_id}.pdf").read_bytes() == pdf
    with pytest.raises(PermissionError, match="read-only"):
        reader.put(restored / "assets/pdfs/revised.pdf", sha(data["revised"]))


@pytest.mark.parametrize("fault", ["missing", "wrong_sha", "short_body"])
def test_failed_restore_does_not_use_local_pdf_or_leave_partial_file(tmp_path, fault):
    bundle, index, data = release(tmp_path)
    client = S3()
    MinioPdfStore(client, "bctc").sync_release(bundle, index)
    key = pdf_object_key(sha(data["inherited"]))
    if fault == "missing":
        del client.objects[key]
    elif fault == "wrong_sha":
        client.objects[key] = data["revised"]
    else:
        client.incomplete = key

    stage = tmp_path / "restore"
    reader = MinioPdfStore(client, "bctc", read_only=True)
    with pytest.raises((OSError, ValueError)):
        reader.restore_release(bundle, index, stage)
    assert (bundle / "assets/pdfs/inherited.pdf").is_file()
    assert not (stage / "bundle/assets/pdfs/inherited.pdf").exists()
    assert not list(stage.rglob("*.part"))


def test_release_refuses_unsafe_pdf_destination(tmp_path):
    bundle, index, _ = release(tmp_path)
    value = json.loads(index.read_text(encoding="utf-8"))
    value["documents"]["inherited"]["pdf"] = "assets/pdfs/../../outside.pdf"
    index.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError, match="PDF path"):
        collect_pdf_manifest(bundle, index)
