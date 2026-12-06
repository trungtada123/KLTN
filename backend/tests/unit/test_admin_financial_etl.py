import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.api.v1 import admin_financial, admin_financial_etl
from app.core import admin_security
from app.core.config import Settings
from app.db.models import AdminAuditRecord, AdminSessionRecord, Base
from app.db.session import get_db
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

PATH = "/api/v1/admin/financial/etl"
DEPLOYMENT = "fabc5930-4bf9-488d-9ce8-ce68e073f59a"
SCHEDULE = "317d20f2-68c0-4c50-aaa9-4927de341de5"
RUN = "3c03f74a-837a-4b5d-9786-31cb8ac93a85"
COOKIE = "a" * 43
CSRF = {"Origin": "http://localhost:5174", "X-Admin-CSRF": "fixture-csrf"}


@pytest.fixture
def environment(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    (tmp_path / "latest.json").write_text(json.dumps({
        "status": "work_pending",
        "run_started_at": now.isoformat(),
        "run_finished_at": now.isoformat(),
        "scan_only": True,
        "tickers": ["PMS", "FPT", "PTX", "HPG", "VCB", "SSI", "BID", "ACB", "PRIVATE:/path"],
        "new_jobs": 0,
        "collection": {"discovery": {"complete": True}},
        "queue": {"waiting_review": 1, "ready": 1},
        "pending_pdfs": [{
            "ticker": "FPT", "stage": "waiting_review", "observed_at": now.isoformat(),
            "sha256": "test", "reason": "PRIVATE-KEY-CANARY",
            "source_path": "C:/private/canary",
        }],
    }), encoding="utf-8")
    settings = Settings(
        _env_file=None,
        admin_enabled=True,
        admin_password_hash="scrypt-v1$fixture",
        admin_cookie_secure=False,
        admin_financial_prefect_api_url="http://127.0.0.1:14220/api",
        admin_financial_prefect_deployment_id=DEPLOYMENT,
        admin_financial_etl_state_dir=tmp_path,
        admin_financial_etl_archive=tmp_path / "archive",
    )
    monkeypatch.setattr(admin_financial_etl, "get_settings", lambda: settings)
    monkeypatch.setattr(admin_security, "get_settings", lambda: settings)
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(AdminSessionRecord(
            token_hash=admin_security.digest(COOKIE),
            csrf_token=CSRF["X-Admin-CSRF"],
            auth_version=admin_security.auth_version(),
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(minutes=20),
        ))
        db.commit()

    def database():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(admin_financial.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = database
    deployment = {
        "id": DEPLOYMENT, "status": "READY", "last_polled": now.isoformat(),
        "paused": False, "tags": [admin_financial_etl.OPERATIONS_TAG],
        "parameter_openapi_schema": {"properties": {"scan_only": {"type": "boolean"}}},
        "schedules": [{
            "id": SCHEDULE, "slug": admin_financial_etl.SCHEDULE_SLUG, "active": True,
            "schedule": {"cron": "0 20 * * *", "timezone": admin_financial_etl.TIMEZONE},
        }],
    }
    remote = {"deployment": deployment, "scan": None, "outage": False, "calls": []}

    def request(req: httpx.Request):
        route = (req.method, req.url.path)
        body = json.loads(req.content) if req.content else None
        remote["calls"].append((*route, body))
        if remote["outage"]:
            return httpx.Response(503, json={"detail": "PRIVATE-ERROR-CANARY"})
        root = f"/api/deployments/{DEPLOYMENT}"
        if route == ("GET", root):
            return httpx.Response(200, json=deployment)
        if route == ("POST", "/api/flow_runs/filter"):
            filter_spec = body["flow_runs"]
            assert filter_spec["deployment_id"] == {"any_": [DEPLOYMENT]}
            if filter_spec.get("tags"):
                return httpx.Response(200, json=[remote["scan"]] if remote["scan"] else [])
            if "expected_start_time" in filter_spec:
                planned = (now + timedelta(hours=10)).isoformat()
                return httpx.Response(200, json=[
                    {"auto_scheduled": False, "expected_start_time": now.isoformat()},
                    {"auto_scheduled": True, "expected_start_time": planned},
                ])
            return httpx.Response(200, json=[{
                "state_type": "FAILED", "end_time": now.isoformat(),
                "message": "PRIVATE-ERROR-CANARY",
            }])
        if route == ("POST", root + "/create_flow_run"):
            remote["scan"] = {"id": RUN, "state_type": "SCHEDULED"}
            return httpx.Response(201, json=remote["scan"])
        if route == ("PATCH", root + f"/schedules/{SCHEDULE}"):
            deployment["schedules"][0].update(body)
            return httpx.Response(204)
        raise AssertionError(route)

    monkeypatch.setattr(admin_financial_etl, "_client", lambda _: httpx.Client(
        base_url="http://127.0.0.1:14220/api/", transport=httpx.MockTransport(request),
    ))
    yield TestClient(app, base_url="http://localhost"), engine, remote, now
    engine.dispose()


def sign_in(client):
    client.cookies.set(admin_security.COOKIE, COOKIE)


def test_schedule_status_separates_worker_and_receipt_and_filters_secrets(environment):
    client, _, remote, now = environment
    assert client.get(PATH).status_code == 401
    assert not remote["calls"]
    sign_in(client)
    response = client.get(PATH)
    assert response.status_code == 200
    assert "PRIVATE" not in response.text
    data = response.json()
    assert data["runner"] == "ready"
    assert data["schedule"] == {
        "time": "20:00", "enabled": True, "timezone": "Asia/Ho_Chi_Minh",
        "next_run_at": (now + timedelta(hours=10)).isoformat(), "scan_only": False,
    }
    assert data["latest_run"] == {"state": "failed", "at": now.isoformat(), "source": "deployment"}
    assert data["latest_result"] == "work_pending" and data["latest_result_at"] == now.isoformat()
    assert data["ready_for_processing"] == 1
    assert data["last_collection"] == {
        "tickers": ["PMS", "FPT", "PTX", "HPG", "VCB", "SSI", "BID", "ACB"],
        "complete": True, "new_jobs": 0, "scan_only": True,
    }
    assert data["pending_review"] == {
        "count": 1, "items": [{
            "ticker": "FPT", "sha256": None, "observed_at": now.isoformat(),
            "title": None, "reason": None, "source_url": None, "pdf_url": None,
            "identity_evidence": {},
        }],
    }
    assert data["ready_reports"] == {"count": 1, "items": []}
    assert data["already_in_catalog"] == {"count": None, "items": []}
    remote["deployment"]["last_polled"] = (now - timedelta(hours=1)).isoformat()
    offline = client.get(PATH).json()
    assert offline["runner"] == "offline"
    assert offline["schedule"]["enabled"] and not offline["can_scan"]


def test_admin_can_open_matching_pdf_for_its_current_queue_stage(environment, tmp_path):
    client, _, remote, now = environment
    pdf = b"%PDF-1.7\n%%EOF\n"
    digest = hashlib.sha256(pdf).hexdigest()
    url = f"{PATH}/review/FPT/{digest}/pdf"
    ready_url = f"{PATH}/ready/FPT/{digest}/pdf"
    review = {
        "ticker": "FPT", "sha256": digest, "current": True,
        "verification": "review", "status": "review",
        "title": "Báo cáo tài chính hợp nhất quý 3/2026",
        "report_frequency": "quarterly", "fiscal_year": 2026, "fiscal_quarter": 3,
        "verification_reason": "company, period and scope could not be verified together",
        "source_page_url": "https://cafef.vn/du-lieu/fpt-1234/bao-cao-tai-chinh.chn",
        "local_path": "PRIVATE:/other/archive.pdf",
        "identity_evidence": {
            "company": {"value": "  Tập đoàn    FPT  ", "page": 1, "source": "PRIVATE"},
            "period": {"value": "2026-09-31", "page": 2},
            "scope": {"value": "invalid-scope", "page": 9},
        },
    }
    receipt_path = tmp_path / "latest.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["pending_pdfs"][0]["sha256"] = digest
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    db_path = tmp_path / "recurring.sqlite3"
    with closing(sqlite3.connect(db_path)) as store, store:
        store.execute("CREATE TABLE job (ticker, sha256, stage, record)")
        store.execute("INSERT INTO job VALUES (?, ?, 'waiting_review', ?)", (
            "FPT", digest, json.dumps(review),
        ))
    file = tmp_path / "archive" / "pdfs" / digest[:2] / f"{digest}.pdf"
    file.parent.mkdir(parents=True)
    file.write_bytes(pdf)

    assert client.get(url).status_code == 401
    assert client.get(ready_url).status_code == 401
    sign_in(client)
    assert client.get(ready_url).status_code == 404
    assert client.get(url.replace("/FPT/", "/HPG/")).status_code == 404
    assert client.get(url.replace(digest, "a" * 64)).status_code == 404
    response = client.get(url)
    assert response.status_code == 200 and response.content == pdf
    assert response.headers["content-type"] == "application/pdf"
    assert "no-store" in response.headers["cache-control"]
    assert not remote["calls"]

    status = client.get(PATH)
    assert "PRIVATE" not in status.text
    assert status.json()["pending_review"]["items"] == [{
        "ticker": "FPT", "sha256": digest, "observed_at": now.isoformat(),
        "title": review["title"], "reason": "identity_unconfirmed",
        "source_url": review["source_page_url"], "pdf_url": url,
        "identity_evidence": {"company": {"value": "Tập đoàn FPT", "page": 1}},
    }]
    file.write_bytes(pdf + b"different bytes")
    assert client.get(url).status_code == 503

    for non_disclosure in (
        "https://cafef.vn@unexpected.example/path",
        "https://cafef.vn/du-lieu/ajax/ajaxcongbothongtin.ashx?symbol=FPT",
        "https://cafef.vn/du-lieu/hpg-1234/bao-cao-tai-chinh.chn",
    ):
        with closing(sqlite3.connect(db_path)) as store, store:
            review["source_page_url"] = non_disclosure
            store.execute("UPDATE job SET record=?", (json.dumps(review),))
        item = client.get(PATH).json()["pending_review"]["items"][0]
        assert item["source_url"] is None and item["pdf_url"] == url
    for reason, code in (
        ("PDF needs local OCR for identity", "identity_needs_local_ocr"),
        ("Local OCR did not confirm report identity", "identity_local_ocr_inconclusive"),
        ("PRIVATE-CANARY", None),
    ):
        with closing(sqlite3.connect(db_path)) as store, store:
            review["verification_reason"] = reason
            store.execute("UPDATE job SET record=?", (json.dumps(review),))
        result = client.get(PATH)
        assert result.json()["pending_review"]["items"][0]["reason"] == code
        assert "PRIVATE-CANARY" not in result.text
    with closing(sqlite3.connect(db_path)) as store, store:
        review["verification_reason"] = "Local OCR did not confirm report identity"
        review["observations"] = ["page 1: period or frequency disagrees with source"]
        review["disclosure_page_url"] = "https://cafef.vn/du-lieu/fpt-5678/cong-bo.chn"
        store.execute("UPDATE job SET record=?", (json.dumps(review),))
    item = client.get(PATH).json()["pending_review"]["items"][0]
    assert item["source_url"] == review["disclosure_page_url"] and item["pdf_url"] == url
    assert item["reason"] == "identity_period_conflict"
    receipt["pending_pdfs"][0]["stage"] = "ready"
    receipt["queue"] = {"ready": 1}
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    with closing(sqlite3.connect(db_path)) as store, store:
        review.update(verification="verified", status="verified")
        review["identity_evidence"].update(
            scope={"value": "combined", "page": 9},
            period={"value": "2026-09-30", "page": 2},
        )
        review.pop("verification_reason")
        review.pop("observations")
        store.execute("UPDATE job SET stage='ready',record=?", (json.dumps(review),))
    assert client.get(url).status_code == 404
    assert client.get(ready_url).status_code == 503
    file.write_bytes(pdf)
    assert client.get(ready_url.replace("/FPT/", "/HPG/")).status_code == 404
    assert client.get(ready_url).content == pdf
    data = client.get(PATH).json()
    assert data["pending_review"] == {"count": 0, "items": []}
    assert data["ready_reports"]["items"][0]["pdf_url"] == ready_url
    assert data["ready_reports"]["items"][0]["verified_period"] == {
        "frequency": "quarterly", "year": 2026, "quarter": 3,
    }
    assert data["ready_reports"]["items"][0]["identity_evidence"] == {
        "company": {"value": "Tập đoàn FPT", "page": 1},
        "period": {"value": "2026-09-30", "page": 2},
        "scope": {"value": "combined", "page": 9},
    }
    with closing(sqlite3.connect(db_path)) as store, store:
        review.pop("identity_evidence")
        review.update(issuer_name="Tập đoàn FPT", report_scope="consolidated", verification_page=3,
                      fiscal_year=2026, fiscal_quarter=3, report_frequency="quarterly")
        store.execute("UPDATE job SET record=?", (json.dumps(review),))
    ready = client.get(PATH).json()["ready_reports"]["items"][0]
    assert ready["identity_evidence"] == {
        "company": {"value": "Tập đoàn FPT", "page": 3},
        "period": {"value": "2026-Q3", "page": 3},
        "scope": {"value": "consolidated", "page": 3},
    }
    for frequency in ("semiannual", "annual"):
        with closing(sqlite3.connect(db_path)) as store, store:
            review.update(report_frequency=frequency, fiscal_quarter=None)
            store.execute("UPDATE job SET record=?", (json.dumps(review),))
        ready = client.get(PATH).json()["ready_reports"]["items"][0]
        assert ready["verified_period"] == {"frequency": frequency, "year": 2026, "quarter": None}
        assert ready["title"] == "Báo cáo tài chính hợp nhất quý 3/2026"

    for value in ("2026-Q3", "2026-H1", "2026"):
        with closing(sqlite3.connect(db_path)) as store, store:
            review.update(verification_method="cafef_disclosure", verification_page=None,
                          identity_evidence={"period": {"value": value, "page": None}})
            store.execute("UPDATE job SET record=?", (json.dumps(review),))
        ready = client.get(PATH).json()["ready_reports"]["items"][0]
        assert ready["identity_source"] == "cafef_disclosure"
        assert ready["identity_evidence"] == {"period": {"value": value, "page": None}}


def test_ready_preview_shows_newer_reports_without_changing_review_order(environment, tmp_path):
    client, _, _, now = environment
    receipt_path = tmp_path / "latest.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["pending_pdfs"] = [
        {"ticker": "FPT", "stage": stage, "sha256": f"{day:064x}",
         "observed_at": (now + timedelta(days=day)).isoformat()}
        for day in range(23)
        for stage in ("ready", "waiting_review")
    ]
    receipt["queue"] = {"waiting_review": 23, "ready": 23}
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    sign_in(client)
    data = client.get(PATH).json()
    ready = [int(row["sha256"], 16) for row in data["ready_reports"]["items"]]
    assert ready == list(range(22, 2, -1))
    assert [int(row["sha256"], 16) for row in data["pending_review"]["items"]] == list(range(20))


def test_reused_catalog_evidence_is_separate_from_queue_and_links_use_manifest_pin(
    environment, tmp_path,
):
    client, _, _, now = environment
    pin = "b" * 64
    report = {
        "ticker": "PTX", "sha256": "a" * 64, "title": "BCTC tổng hợp",
        "observed_at": now.isoformat(), "matched_catalog": "serving", "document_id": "ptx_q3",
        "source_page_url": "https://cafef.vn/du-lieu/ptx-3000000/bao-cao.chn",
        "catalog_manifest_sha256": pin, "local_path": "PRIVATE:/workspace/archive.pdf",
        "identity_evidence": {
            "company": {"value": "Petrolimex Nghệ Tĩnh", "page": True},
            "period": {"value": "2026-Q3", "page": 2},
            "scope": {"value": "combined", "page": 9},
        },
    }
    receipt_file = tmp_path / "latest.json"
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    receipt["existing_reports"] = [report, {**report, "ticker": "PRIVATE:/unrecognized"}]
    receipt["queue"]["already_in_catalog"] = 1
    receipt_file.write_text(json.dumps(receipt), encoding="utf-8")
    sign_in(client)
    response = client.get(PATH)
    assert "PRIVATE" not in response.text
    data = response.json()
    assert data["ready_for_processing"] == 1
    assert data["pending_review"]["count"] == 1
    assert data["already_in_catalog"] == {"count": 1, "items": [{
        "ticker": "PTX", "sha256": report["sha256"], "title": "BCTC tổng hợp",
        "observed_at": now.isoformat(), "matched_catalog": "serving",
        "source_url": report["source_page_url"],
        "pdf_url": f"/api/v1/admin/financial/documents/ptx_q3/pdf?manifest_sha256={pin}",
        "identity_evidence": {
            "company": {"value": "Petrolimex Nghệ Tĩnh", "page": None},
            "period": {"value": "2026-Q3", "page": 2},
            "scope": {"value": "combined", "page": 9},
        },
    }]}


def test_operator_scan_is_source_only_and_reuses_active_prefect_run(environment):
    client, engine, remote, _ = environment
    sign_in(client)
    assert client.post(PATH + "/scan", json={}).status_code == 403
    assert not remote["calls"]
    first = client.post(PATH + "/scan", headers=CSRF, json={})
    second = client.post(PATH + "/scan", headers=CSRF, json={})
    assert first.json() == {"id": RUN, "state": "scheduled", "queued": True}
    assert second.json() == {"id": RUN, "state": "scheduled", "queued": False}
    creates = [body for _, path, body in remote["calls"] if path.endswith("/create_flow_run")]
    assert len(creates) == 1
    assert creates[0]["parameters"] == {"scan_only": True}
    assert creates[0]["idempotency_key"].startswith(admin_financial_etl.SCAN_TAG)
    with Session(engine) as db:
        rows = db.scalars(select(AdminAuditRecord).order_by(AdminAuditRecord.created_at)).all()
        assert [row.outcome for row in rows] == [
            "requested", "queued", "requested", "already_queued",
        ]
        assert all(row.actor == "operator" for row in rows)


def test_operator_schedule_update_confirms_prefect_and_records_before_after(environment):
    client, engine, remote, _ = environment
    sign_in(client)
    invalid = client.post(PATH + "/schedule", headers=CSRF, json={"time": "* *", "enabled": True})
    assert invalid.status_code == 422 and not remote["calls"]
    response = client.post(PATH + "/schedule", headers=CSRF, json={
        "time": "21:17", "enabled": False,
    })
    assert response.status_code == 200
    assert response.json() == {
        "enabled": False, "time": "21:17", "timezone": "Asia/Ho_Chi_Minh", "next_run_at": None,
        "scan_only": False,
    }
    with Session(engine) as db:
        row = db.scalar(select(AdminAuditRecord).where(AdminAuditRecord.outcome == "applied"))
        assert row.targets == ["20:00 active", "21:17 paused"]
    assert client.get(PATH).json()["runner"] == "ready"


def test_prefect_failure_and_legacy_deployment_keep_work_safe(environment):
    client, engine, remote, _ = environment
    sign_in(client)
    remote["deployment"]["tags"] = []
    legacy = client.get(PATH).json()
    assert legacy["schedule"]["time"] == "20:00" and not legacy["can_edit_schedule"]
    assert client.post(PATH + "/scan", headers=CSRF, json={}).status_code == 409
    remote["outage"] = True
    unavailable = client.get(PATH).json()
    assert unavailable["runner"] == "unconfirmed" and unavailable["pending_review"]["count"] == 1
    response = client.post(PATH + "/scan", headers=CSRF, json={})
    assert response.status_code == 503 and "PRIVATE" not in response.text
    assert not any(path.endswith("/create_flow_run") for _, path, _ in remote["calls"])
    with Session(engine) as db:
        outcomes = [r.outcome for r in db.scalars(select(AdminAuditRecord)).all()]
        assert "unconfirmed" in outcomes and "queued" not in outcomes
