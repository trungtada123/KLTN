import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from app.api.v1.financial_reports import conversation_report_owner, router
from app.contexts.query.application.conversation_history import owner_hash
from app.core.config import Settings
from app.db.models import ConversationRecord, ConversationTurnRecord
from app.db.session import get_db
from app.integrations.financial_reports import ExactTurn, FinancialReports
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


def _release(root, label):
    pymupdf = pytest.importorskip("pymupdf")
    pdf = root / "assets/pdfs/report.pdf"
    pdf.parent.mkdir(parents=True)
    with pymupdf.open() as document:
        document.new_page().insert_text((100, 100), label)
        document.save(pdf)
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    manifest = root / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"documents": {"report": {
        "document_id": "report", "display_name": f"PMS · {label}", "pdf_sha256": digest,
    }}}))
    index = root / "index.json"
    row = {"source_id": "cell", "page": 1, "quote": label,
           "box": {"xmin": 0.1, "ymin": 0.2, "xmax": 0.5, "ymax": 0.3}}
    index.write_text(json.dumps({
        "source_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "documents": {"report": {"sha256": digest, "pdf": "assets/pdfs/report.pdf", "rows": [row]}},
    }))
    return index, {**row, "path": pdf, "sha256": digest}


def _service(root, index, history, *, baseline=None):
    legacy = {} if baseline is None else dict(
        financial_reports_legacy_bundle=baseline.parent,
        financial_reports_legacy_exact_index=baseline,
        financial_reports_legacy_exact_index_sha256=hashlib.sha256(baseline.read_bytes()).hexdigest(),
    )
    return FinancialReports(Settings(
        financial_reports_enabled=True,
        financial_reports_bundle=root,
        financial_reports_exact_index=index,
        financial_reports_exact_index_sha256=hashlib.sha256(index.read_bytes()).hexdigest(),
        financial_reports_source_history=history,
        **legacy,
    ))


def _result(turn, quote):
    return {"turn_id": turn, "document_id": "report", "revision": 1,
            "citations": [{"source_id": "cell", "page": 1, "quote": quote}]}


def test_conversation_source_after_new_bundle_restart_and_rollback(tmp_path):
    key, other = "x" * 43, "y" * 43
    conversation = str(uuid4())
    other_conversation = str(uuid4())
    owner = conversation_report_owner(owner_hash(key), conversation)
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False},
    )
    ConversationRecord.__table__.create(engine)
    ConversationTurnRecord.__table__.create(engine)
    now = datetime.now(UTC)
    with Session(engine) as session:
        for identity in (conversation, other_conversation):
            session.add(ConversationRecord(id=identity, owner_hash=owner_hash(key), title="PMS",
                                           created_at=now, updated_at=now))
        session.commit()
        identity = str(uuid4())
        session.add(ConversationTurnRecord(
            id=identity, conversation_id=conversation, client_turn_id=identity, question="PMS",
            resolved_question="PMS", request_context={}, request_options={}, status="success",
            started_at=now, finished_at=now,
            response={"sections": [{"financial": _result("legacy", "old")}]},
        ))
        session.commit()

    baseline, old = _release(tmp_path / "old", "old")
    second, fresh = _release(tmp_path / "new", "new")
    history = tmp_path / "state" / "proofs.sqlite3"
    first = _service(baseline.parent, baseline, history)
    first._save("before", ExactTurn(owner, "report", {"cell": old}, _result("before", "old")))
    first.close()

    app = FastAPI()
    app.include_router(router)

    def database():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = database
    app.state.financial_reports = _service(second.parent, second, history, baseline=baseline)
    app.state.financial_reports._save(
        "after", ExactTurn(owner, "report", {"cell": fresh}, _result("after", "new")),
    )
    path = "/financial-reports/questions"
    headers = {"X-Conversation-Key": key}
    params = {"conversation_id": conversation, "revision": 1}
    with TestClient(app) as client:
        catalog = client.get("/financial-reports", headers=headers).json()
        assert catalog["documents"][0]["sha256"] == fresh["sha256"]
        expected_index = hashlib.sha256(second.read_bytes()).hexdigest()
        assert catalog["catalog_release"]["exact_index_sha256"] == expected_index
        for turn in ("before", "legacy"):
            pdf = client.get(f"{path}/{turn}/pdf", params=params, headers=headers)
            assert pdf.status_code == 200
            assert hashlib.sha256(pdf.content).hexdigest() == old["sha256"]
            source = client.get(f"{path}/{turn}/sources/cell", params=params, headers=headers)
            box = source.json()["boxes"][0]
            assert box == pytest.approx({"x": 0.1, "y": 0.2, "w": 0.4, "h": 0.1})
        assert client.get(f"{path}/before/pdf", params=params,
                          headers={"X-Conversation-Key": other}).status_code == 404
        assert client.get(f"{path}/before/pdf", params={**params, "revision": 2},
                          headers=headers).status_code == 404
        alternate = {**params, "conversation_id": other_conversation}
        other_scope = client.get(f"{path}/before/pdf", params=alternate, headers=headers)
        assert other_scope.status_code == 404
        assert client.get(f"{path}/before/sources/unknown", params=params,
                          headers=headers).status_code == 404

        app.state.financial_reports.close()
        app.state.financial_reports = _service(
            baseline.parent, baseline, history, baseline=baseline,
        )
        pdf = client.get(f"{path}/after/pdf", params=params, headers=headers)
        assert hashlib.sha256(pdf.content).hexdigest() == fresh["sha256"]
        fresh["path"].write_bytes(b"%PDF-altered")
        assert client.get(f"{path}/after/pdf", params=params, headers=headers).status_code == 503
    engine.dispose()
