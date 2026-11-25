"""Operator view of registered financial reports and their installed release."""

import hashlib
import json
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi import Path as PathParam

from app.api.v1.admin_financial_etl import router as etl_router
from app.core.admin_security import Admin
from app.core.config import Settings, get_settings
from app.core.operations_status import financial_observation
from app.integrations.financial_exact_lookup import ExactLookup
from app.integrations.financial_report_selection import fold
from app.integrations.financial_reports import (
    REPORT_CATALOG_MANIFEST,
    SHA256,
    ReportError,
    registered_catalog_documents,
)

router = APIRouter(prefix="/admin/financial", tags=["admin"])
router.include_router(etl_router)
Scope = Literal["separate", "consolidated", "combined", "unknown"]
ETL_STATES = {"verified", "incomplete", "work_pending", "no_new_reports", "coalesced"}


@dataclass(frozen=True)
class InstalledCatalog:
    manifest_sha256: str
    documents: list[dict]
    index: ExactLookup | None
    exact_index_sha256: str | None


def _json_object(path: Path, *, max_bytes: int = 2_000_000) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("Report metadata exceeds its size limit")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Report metadata is not an object")
    return result


def _sha(value: object) -> str | None:
    return value if isinstance(value, str) and SHA256.fullmatch(value) else None


def _inside(path: Path, directory: Path) -> Path:
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(directory):
        raise ValueError("Financial catalog file is outside the registered root")
    return resolved


def _installed_catalog(settings: Settings) -> InstalledCatalog | None:
    bundle, exact_path = settings.financial_reports_bundle, settings.financial_reports_exact_index
    exact_sha = _sha(settings.financial_reports_exact_index_sha256)
    manifest_pin = None
    try:
        if descriptor_path := settings.admin_financial_release:
            descriptor = _json_object(descriptor_path, max_bytes=16_000)
            bundle = descriptor_path.parent / descriptor["bundle"]
            index_value = descriptor.get("exact_index")
            exact_path = (
                descriptor_path.parent / index_value if isinstance(index_value, str) else None
            )
            exact_sha = _sha(descriptor.get("exact_index_sha256"))
            manifest_pin = _sha(descriptor.get("source_manifest_sha256"))
            if manifest_pin is None:
                return None
        if bundle is None:
            return None
        bundle = bundle.resolve(strict=True)
        manifest = _inside(bundle / REPORT_CATALOG_MANIFEST, bundle)
        raw_manifest = manifest.read_bytes()
        manifest_sha = hashlib.sha256(raw_manifest).hexdigest()
        if manifest_pin and manifest_sha != manifest_pin:
            return None
        documents = registered_catalog_documents(raw_manifest)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ReportError):
        return None

    index = None
    if exact_path and exact_sha:
        try:
            _inside(bundle / "assets/pdfs", bundle)
            verified = ExactLookup(bundle, exact_path, exact_sha)
            if verified.manifest_hash == manifest_sha and isinstance(verified.documents, dict):
                index = verified
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
    return InstalledCatalog(manifest_sha, documents, index, exact_sha if index else None)


def _update_receipt(path: Path | None) -> dict | None:
    if path is None:
        return None
    try:
        entry = _json_object(path)
        status = entry["status"]
        if status not in ETL_STATES:
            return None
        if started := entry.get("run_started_at"):
            stamp = datetime.fromisoformat(started)
            if stamp.utcoffset() is None:
                return None
        else:
            stamp = date.fromisoformat(entry["run_date"])
        verified, errors = entry.get("verified"), entry.get("errors")
        return {
            "observed_at": stamp.isoformat(),
            "status": status,
            "verified_count": len(verified) if isinstance(verified, list) else None,
            "error_count": len(errors) if isinstance(errors, list) else None,
            "served_manifest": _sha(entry.get("served_manifest")),
        }
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _pdf_registration(catalog: InstalledCatalog, document: dict) -> dict | None:
    if catalog.index is None:
        return None
    try:
        row = catalog.index.registered_pdf(document)
        if _inside(row["path"], catalog.index.pdf_root).is_file():
            return row
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def _index_state(catalog: InstalledCatalog, document: dict) -> str:
    if catalog.index is not None:
        entry = catalog.index.documents.get(document["document_id"])
        if isinstance(entry, dict) and entry.get("sha256") == document["sha256"]:
            return "confirmed"
    return "unconfirmed"


def _registered_end(catalog: InstalledCatalog, document: dict) -> str | None:
    end = document.get("period_end")
    if end is None and catalog.index is not None and _index_state(catalog, document) == "confirmed":
        period = catalog.index.documents[document["document_id"]].get("report_period") or {}
        witnesses = period.get("witnesses") if isinstance(period, dict) else None
        if isinstance(witnesses, list) and any(
            isinstance(witness, dict)
            and witness.get("kind") == "CANONICAL_REPORT_COVER" and witness.get("page") == 1
            and witness.get("source_unit_id") and witness.get("exact_quote")
            for witness in witnesses
        ):
            value = period.get("value")
            end = value.get("end") if isinstance(value, dict) else None
    try:
        return date.fromisoformat(end).isoformat() if isinstance(end, str) else None
    except ValueError:
        return None


def _catalog_item(catalog: InstalledCatalog, document: dict) -> dict:
    doc_id = document["document_id"]
    pdf_url = None
    if _pdf_registration(catalog, document):
        pdf_url = (
            f"/api/v1/admin/financial/documents/{doc_id}/pdf"
            f"?manifest_sha256={catalog.manifest_sha256}"
        )
    return {
        "document_id": doc_id,
        "ticker": document.get("ticker"),
        "title": document["title"],
        "period": document.get("period"),
        "period_end": document.get("period_end"),
        "scope": document.get("catalog_scope", "unknown"),
        "provenance": document["provenance"],
        "sha256": document["sha256"],
        "current": document["catalog_current"],
        "index_state": _index_state(catalog, document),
        "pdf_url": pdf_url,
    }


@router.get("/catalog")
def catalog_status(
    current: Admin,
    ticker: str = Query(default="", max_length=24),
    period: str = Query(default="", max_length=96),
    scope: Scope | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=25, ge=1, le=100),
):
    settings = get_settings()
    observed_at = datetime.now(UTC)
    reference_status_dir = settings.admin_financial_operations_status_dir
    worker = financial_observation(
        reference_status_dir or settings.operations_status_dir, now=observed_at,
    )
    if (
        reference_status_dir
        and reference_status_dir != settings.operations_status_dir
        and worker["source"]
    ):
        worker["source"] = "reference_main_api"
    catalog = _installed_catalog(settings)
    payload = {
        "observed_at": observed_at,
        "catalog_status": "unconfirmed",
        "release": None,
        "worker": worker,
        "update": _update_receipt(settings.admin_financial_update_receipt),
        "items": [],
        "total": 0,
        "offset": offset,
        "limit": limit,
    }
    if catalog is None:
        return payload

    query_ticker = ticker.strip().upper()
    query_period = fold(period.strip())
    if query_period.count("/") == 2:
        with suppress(ValueError):
            query_period = datetime.strptime(query_period, "%d/%m/%Y").date().isoformat()
    documents = [
        {**doc, "period_end": _registered_end(catalog, doc)} for doc in catalog.documents
        if (not query_ticker or (doc.get("ticker") or "").upper() == query_ticker)
        and (scope is None or doc.get("catalog_scope", "unknown") == scope)
    ]
    documents = [
        doc for doc in documents
        if not query_period or any(
            query_period in fold(doc.get(field) or "")
            for field in ("period", "period_end", "title")
        )
    ]
    documents.sort(key=lambda doc: (doc.get("ticker") or "", doc["title"], doc["document_id"]))
    release = worker["catalog_release"]
    serving = (
        worker["status"] == "ready" and release is not None and catalog.index is not None
        and release["source_manifest_sha256"] == catalog.manifest_sha256
        and release["exact_index_sha256"] == catalog.exact_index_sha256
    )
    payload.update(
        catalog_status="serving" if serving else "installed",
        release={
            "manifest_sha256": catalog.manifest_sha256,
            "exact_index_sha256": catalog.exact_index_sha256,
            "index_state": "confirmed" if catalog.index else "unconfirmed",
            "document_count": len(catalog.documents),
        },
        items=[_catalog_item(catalog, document) for document in documents[offset:offset + limit]],
        total=len(documents),
    )
    return payload


@router.get("/documents/{document_id}/pdf", response_class=Response)
def registered_report_pdf(
    current: Admin,
    document_id: str = PathParam(pattern=r"^[A-Za-z0-9_-]{1,128}$"),
    manifest_sha256: str | None = Query(default=None, pattern=r"^[a-f0-9]{64}$"),
) -> Response:
    catalog = _installed_catalog(get_settings())
    if catalog is None or catalog.index is None:
        raise HTTPException(503, "Chưa xác nhận được danh mục và chỉ mục BCTC.")
    if manifest_sha256 is not None and manifest_sha256 != catalog.manifest_sha256:
        raise HTTPException(409, "Phiên bản kho BCTC đã đổi. Hãy làm mới danh sách.")
    document = next((doc for doc in catalog.documents if doc["document_id"] == document_id), None)
    if document is None or not (registration := _pdf_registration(catalog, document)):
        raise HTTPException(404, "PDF chưa được đăng ký hoặc hiện không khả dụng.")
    try:
        data = catalog.index.pdf(registration)
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(503, "PDF hiện không khớp với tài liệu đã đăng ký.") from None
    return Response(
        data,
        media_type="application/pdf",
        headers={"Content-Disposition": "inline; filename=report.pdf"},
    )
