import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest
from app.api.v1 import admin_financial
from app.core import admin_security
from app.core.config import Settings
from app.db.session import get_db
from fastapi import FastAPI
from fastapi.testclient import TestClient

BASE = "/api/v1/admin/financial"
PDF = b"%PDF-1.4\nregistered public report"
DOC_ID = "hpg_separate_2025"


def write_json(path: Path, data: dict) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False).encode()
    path.write_bytes(payload)
    return sha256(payload).hexdigest()


@pytest.fixture
def installed(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    pdf = bundle / "assets/pdfs/report.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(PDF)
    pdf_sha = sha256(PDF).hexdigest()
    documents = {
        DOC_ID: {
            "document_id": DOC_ID,
            "display_name": "HPG · BCTC riêng bán niên 2025",
            "pdf_sha256": pdf_sha,
            "disclosure": {"source": "hnx"},
        },
        "acb_consolidated_2026": {
            "document_id": "acb_consolidated_2026",
            "display_name": "ACB · BCTC hợp nhất quý I 2026",
            "pdf_sha256": "3" * 64,
            "disclosure": {"source": "ssc", "period_end": "2026-03-31"},
        },
    }
    manifest = bundle / admin_financial.REPORT_CATALOG_MANIFEST
    manifest_sha = write_json(manifest, {"documents": documents})
    index = tmp_path / "exact-lookup.json"
    index_sha = write_json(index, {
        "source_manifest_sha256": manifest_sha,
        "documents": {DOC_ID: {
            "pdf": "assets/pdfs/report.pdf", "sha256": pdf_sha,
            "report_period": {
                "value": {"kind": "instant", "end": "2025-06-30"},
                "witnesses": [{
                    "kind": "CANONICAL_REPORT_COVER", "page": 1,
                    "source_unit_id": "cover", "exact_quote": "Kỳ kết thúc ngày 30/06/2025",
                }],
            },
        }},
    })
    descriptor = tmp_path / "release.json"
    write_json(descriptor, {
        "bundle": bundle.name,
        "exact_index": index.name,
        "source_manifest_sha256": manifest_sha,
        "exact_index_sha256": index_sha,
    })
    receipt = tmp_path / "summary.json"
    write_json(receipt, {
        "run_started_at": "2026-11-22T08:30:00+07:00",
        "status": "incomplete",
        "verified": [{"private_path": "private/owner-data"}],
        "errors": [{"api_key": "PRIVATE-KEY-CANARY"}],
        "served_manifest": manifest_sha,
    })
    status_dir = tmp_path / "operations"
    settings = Settings(
        _env_file=None,
        admin_enabled=True,
        admin_password_hash="scrypt-v1$fixture",
        admin_financial_release=descriptor,
        admin_financial_update_receipt=receipt,
        operations_status_dir=status_dir,
    )
    monkeypatch.setattr(admin_financial, "get_settings", lambda: settings)
    monkeypatch.setattr(admin_security, "get_settings", lambda: settings)
    app = FastAPI()
    app.include_router(admin_financial.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: None
    return app, settings, pdf, manifest, manifest_sha, index, index_sha, receipt, bundle


def authorized(app):
    app.dependency_overrides[admin_security.require_admin] = lambda: object()
    return TestClient(app)


def test_financial_catalog_requires_admin_session(installed):
    app = installed[0]
    client = TestClient(app)
    for endpoint in ("/catalog", f"/documents/{DOC_ID}/pdf"):
        assert client.get(BASE + endpoint, headers={"X-User-ID": "admin"}).status_code == 401


def test_catalog_filters_reports_and_exposes_only_safe_etl_metadata(installed):
    app, _, _, _, manifest_sha, _, index_sha, _, _ = installed
    client = authorized(app)
    response = client.get(BASE + "/catalog", params={
        "ticker": "hpg", "period": "ban nien 2025", "scope": "separate", "limit": 1,
    })
    assert response.status_code == 200
    body = response.json()
    assert body["catalog_status"] == "installed"
    assert body["worker"]["status"] == "unknown"
    assert body["release"] == {
        "manifest_sha256": manifest_sha,
        "exact_index_sha256": index_sha,
        "document_count": 2,
        "index_state": "confirmed",
    }
    assert body["total"] == len(body["items"]) == 1
    report = body["items"][0]
    assert report["document_id"] == DOC_ID and report["index_state"] == "confirmed"
    assert report["period_end"] == "2025-06-30"
    for period in ("2025-06-30", "30/06/2025"):
        assert client.get(BASE + "/catalog", params={"period": period}).json()["total"] == 1
    assert client.get(report["pdf_url"]).content == PDF
    assert body["update"] == {
        "observed_at": "2026-11-22T08:30:00+07:00",
        "status": "incomplete", "verified_count": 1, "error_count": 1,
        "served_manifest": manifest_sha,
    }
    assert "private/owner-data" not in response.text and "PRIVATE-KEY-CANARY" not in response.text
    page = client.get(BASE + "/catalog", params={"offset": 1, "limit": 1}).json()
    assert page["total"] == 2 and page["items"][0]["ticker"] == "HPG"
    another = client.get(BASE + "/catalog", params={"scope": "consolidated"}).json()["items"][0]
    assert another["pdf_url"] is None and another["index_state"] == "unconfirmed"


@pytest.mark.parametrize("use_reference", [False, True])
def test_catalog_requires_fresh_worker_and_matching_pins(installed, use_reference):
    app, settings, _, _, manifest_sha, _, index_sha, _, _ = installed
    client = authorized(app)
    status = {
        "version": 1,
        "observed_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        "financial_status": "ready",
        "source_manifest_sha256": manifest_sha,
        "exact_index_sha256": index_sha,
    }
    heartbeat = settings.operations_status_dir / "main.json"
    source = "main_api"
    if use_reference:
        write_json(heartbeat, status)
        reference = settings.operations_status_dir.parent / "reference"
        settings.admin_financial_operations_status_dir = reference
        heartbeat = reference / "main.json"
        source = "reference_main_api"
        body = client.get(BASE + "/catalog").json()
        assert body["catalog_status"] == "installed"
        assert body["worker"]["source"] is None

    write_json(heartbeat, status)
    body = client.get(BASE + "/catalog").json()
    assert body["catalog_status"] == "serving"
    assert body["worker"]["source"] == source
    for pin in ("source_manifest_sha256", "exact_index_sha256"):
        write_json(heartbeat, {**status, pin: "f" * 64})
        assert client.get(BASE + "/catalog").json()["catalog_status"] == "installed"
    write_json(heartbeat, {
        **status, "observed_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
    })
    body = client.get(BASE + "/catalog").json()
    assert body["catalog_status"] == "installed"
    assert body["worker"]["status"] == "unknown"
    assert body["worker"]["observed_at"] is not None
    assert body["worker"]["source"] == source


def test_bad_index_and_missing_receipt_leave_catalog_visible(installed):
    app, _, _, _, _, index, _, receipt, _ = installed
    client = authorized(app)
    index.write_text("tampered")
    receipt.unlink()
    body = client.get(BASE + "/catalog", params={"ticker": "HPG"}).json()
    assert body["catalog_status"] == "installed" and body["release"]["index_state"] == "unconfirmed"
    assert body["update"] is None and body["items"][0]["pdf_url"] is None
    assert client.get(BASE + f"/documents/{DOC_ID}/pdf").status_code == 503


def test_pdf_rejects_stale_pins_unknown_ids_and_modified_bytes(installed):
    app, _, pdf, _, _, _, _, _, _ = installed
    client = authorized(app)
    path = BASE + f"/documents/{DOC_ID}/pdf"
    assert client.get(path, params={"manifest_sha256": "0" * 64}).status_code == 409
    assert client.get(BASE + "/documents/not_registered/pdf").status_code == 404
    pdf.write_bytes(b"%PDF-1.4\nmodified")
    assert client.get(path).status_code == 503


def test_pdf_index_path_cannot_leave_registered_pdf_root(installed):
    app, settings, _, _, manifest_sha, index, _, _, bundle = installed
    (bundle / "internal.pdf").write_bytes(PDF)
    index_sha = write_json(index, {
        "source_manifest_sha256": manifest_sha,
        "documents": {DOC_ID: {"pdf": "internal.pdf", "sha256": sha256(PDF).hexdigest()}},
    })
    write_json(settings.admin_financial_release, {
        "bundle": bundle.name,
        "exact_index": index.name,
        "source_manifest_sha256": manifest_sha,
        "exact_index_sha256": index_sha,
    })
    client = authorized(app)
    assert client.get(BASE + f"/documents/{DOC_ID}/pdf").status_code == 404
    body = client.get(BASE + "/catalog", params={"ticker": "HPG"}).json()
    assert body["items"][0]["pdf_url"] is None


def test_native_launcher_pins_work_without_a_release_descriptor(installed):
    app, settings, _, manifest, _, index, index_sha, _, bundle = installed
    client = authorized(app)
    settings.admin_financial_release = None
    settings.financial_reports_bundle = bundle
    settings.financial_reports_exact_index = index
    settings.financial_reports_exact_index_sha256 = index_sha
    body = client.get(BASE + "/catalog").json()
    assert body["release"]["document_count"] == 2
    assert body["release"]["index_state"] == "confirmed"
    manifest.unlink()
    body = client.get(BASE + "/catalog").json()
    assert body["catalog_status"] == "unconfirmed"
    assert body["items"] == [] and body["observed_at"]
