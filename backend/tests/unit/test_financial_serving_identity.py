import hashlib
import json
import re
import sys
from pathlib import Path

import pytest
from app.contexts.financial.application.serving_identity import SCORER
from app.core.config import Settings
from app.integrations.financial_reports import FinancialReports, ReportError

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts/financial-r2"))
from releases import (  # noqa: E402
    MANIFEST,
    catalog_matches,
    serving_environment,
    serving_identity,
    validate_release,
)


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return _sha(path)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def release_files(tmp_path):
    bundle = tmp_path / "bundle"
    client = bundle / "integration/client.py"
    client.parent.mkdir(parents=True)
    client.touch()
    pdf = bundle / "assets/pdfs/document.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-bctc")
    pdf_sha = _sha(pdf)
    source_sha = _json(bundle / MANIFEST, {"documents": {"hpg": {
        "document_id": "hpg", "pdf_sha256": pdf_sha, "display_name": "HPG · first report",
    }}})
    bundle_sha = _json(bundle / "BUNDLE_MANIFEST.json", {"files": []})
    scorer = bundle / SCORER
    scorer.parent.mkdir(parents=True)
    scorer.touch()
    exact = tmp_path / "exact-lookup.json"
    exact_sha = _json(exact, {
        "source_manifest_sha256": source_sha, "documents": {
            "hpg": {"sha256": pdf_sha, "pdf": "assets/pdfs/document.pdf"},
        },
    })
    vector = tmp_path / "vectors.json"
    vector_sha = _json(vector, {
        "schema_version": 1, "release_sha256": source_sha, "exact_index_sha256": exact_sha,
        "bundle_manifest_sha256": bundle_sha, "scorer_sha256": _sha(scorer),
        "dimension": 1024, "metric": "Dot", "point_count": 20, "verified_vectors": 20,
        "collection": "release_B", "documents": {"hpg": {
            "pdf_sha256": pdf_sha, "chunks_sha256": "1" * 64, "corpus_sha256": "2" * 64,
            "point_count": 20,
        }},
    })
    release = {
        "bundle": str(bundle), "exact_index": str(exact),
        "source_manifest_sha256": source_sha, "exact_index_sha256": exact_sha,
    }
    a = {**release, "serving": {"release_id": "A", "vector_backend": "faiss"}}
    b = {**release, "serving": {
        "release_id": "B", "vector_backend": "faiss", "shadow_backend": "qdrant",
        "vector_collection": "release_B", "vector_manifest": vector.name,
        "vector_manifest_sha256": vector_sha,
    }}
    return release, a, b, pdf_sha


def _catalog(release, monkeypatch):
    for key, value in serving_environment(release).items():
        monkeypatch.setenv(key, value)
    settings = Settings(
        financial_reports_enabled=True,
        financial_reports_bundle=Path(release["bundle"]),
        financial_reports_exact_index=Path(release["exact_index"]),
        financial_reports_exact_index_sha256=release["exact_index_sha256"],
    )
    return FinancialReports(settings).catalog()


def test_same_data_distinguishes_faiss_and_qdrant_shadow_config(
    release_files, monkeypatch, tmp_path,
):
    legacy, a, b, _ = release_files
    legacy = validate_release(legacy, tmp_path)
    a, b = validate_release(a, tmp_path), validate_release(b, tmp_path)
    assert validate_release(b, tmp_path) == b
    a_catalog, b_catalog = _catalog(a, monkeypatch), _catalog(b, monkeypatch)
    assert catalog_matches(a_catalog, a) and catalog_matches(b_catalog, b)
    assert not catalog_matches(a_catalog, b)
    assert not catalog_matches(b_catalog, a)
    assert not catalog_matches(b_catalog, legacy)
    assert re.fullmatch(r"[a-f0-9]{32}", b_catalog["catalog_release"]["serving_instance"])
    assert "vector_manifest" not in b_catalog["catalog_release"]
    assert "A" == a_catalog["catalog_release"]["release_id"]
    assert "release_B" == b_catalog["catalog_release"]["vector_collection"]
    assert a_catalog["catalog_release"]["pdf_manifest_sha256"] == (
        b_catalog["catalog_release"]["pdf_manifest_sha256"]
    )
    assert serving_identity(a)["serving_sha256"] != serving_identity(b)["serving_sha256"]
    assert catalog_matches(_catalog(legacy, monkeypatch), legacy)
    assert not catalog_matches(
        {**b_catalog, "catalog_release": b["serving"] | {"release_id": "A"}}, a
    )


@pytest.mark.parametrize("change", ["manifest", "collection", "backend"])
def test_descriptor_rejects_unverified_vector_config(release_files, tmp_path, change):
    _, _, b, _ = release_files
    if change == "manifest":
        (tmp_path / "vectors.json").write_text("{}")
    elif change == "collection":
        b["serving"]["vector_collection"] = "outside"
    else:
        b["serving"]["vector_backend"] = "qdrant"
    with pytest.raises(ValueError):
        validate_release(b, tmp_path)


def test_catalog_identity_requires_intact_vector_manifest(release_files, tmp_path, monkeypatch):
    _, _, b, _ = release_files
    b = validate_release(b, tmp_path)
    original = _catalog(b, monkeypatch)["catalog_release"]
    assert original["shadow_backend"] == "qdrant"
    (tmp_path / "vectors.json").write_text("{}")
    with pytest.raises(ReportError):
        _catalog(b, monkeypatch)


def test_serving_environment_clears_shadow_on_faiss(release_files, tmp_path, monkeypatch):
    _, a, b, _ = release_files
    a, b = validate_release(a, tmp_path), validate_release(b, tmp_path)
    monkeypatch.setenv("BCTC_R2_QDRANT_MODE", "shadow")
    monkeypatch.setenv("BCTC_R2_QDRANT_TRACE", "/tmp/qa-shadow.jsonl")
    assert serving_environment(b)["BCTC_R2_QDRANT_MODE"] == "shadow"
    assert serving_environment(a)["BCTC_R2_QDRANT_MODE"] == "trace"
    assert serving_environment(a)["BCTC_R2_QDRANT_INVENTORY"] == ""


def test_descriptor_preserves_only_complete_pdf_restore(release_files, tmp_path):
    _, a, _, pdf_sha = release_files
    row = {"document_id": "hpg", "sha256": pdf_sha, "object_key": f"bctc/pdfs/{pdf_sha}.pdf"}
    pins = {name: a[name] for name in ("source_manifest_sha256", "exact_index_sha256")}
    inventory = _json(tmp_path / "pdfs.json", {"version": 1, **pins, "documents": [row]})
    receipt = {
        "status": "passed", **pins, "inventory_sha256": inventory,
        "gets": [{**row, "bytes": 9, "get_sha256": "verified"}],
    }
    restore_sha = _json(tmp_path / "restored.json", receipt)
    a["pdf_storage"] = {
        "backend": "minio", "inventory": "pdfs.json", "inventory_sha256": inventory,
        "restore_receipt": "restored.json", "restore_receipt_sha256": restore_sha,
    }
    restored = validate_release(a, tmp_path)
    assert restored["pdf_storage"]["restore_receipt"] == str(tmp_path / "restored.json")
    receipt["gets"] = []
    a["pdf_storage"]["restore_receipt_sha256"] = _json(tmp_path / "restored.json", receipt)
    with pytest.raises(ValueError, match="MinIO restore proof differs"):
        validate_release(a, tmp_path)
