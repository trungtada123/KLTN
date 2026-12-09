import asyncio
import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from app.api.v1.financial_reports import conversation_report_owner, router
from app.contexts.query.application.conversation_history import owner_hash
from app.core.config import Settings
from app.db.models import ConversationRecord, ConversationTurnRecord
from app.db.session import get_db
from app.integrations.financial_reports import ExactTurn, FinancialReports, RelatedTurn
from app.integrations.telegram.financial_sources import fetch_pdf, fetch_preview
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


def _service(root, index, history, *, baseline=None, cache=None):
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
        financial_reports_pdf_cache_dir=cache,
        **legacy,
    ))


def _result(turn, quote):
    return {"turn_id": turn, "document_id": "report", "revision": 1,
            "citations": [{"source_id": "cell", "page": 1, "quote": quote}]}


def test_r2_block_geometry_survives_restart_without_atomic_grounding(tmp_path):
    root = tmp_path / "release"
    index, source = _release(root, "test")
    workspace = root / "workspace/finagent_v1_1"
    manifest = workspace / "configs/pilot_source_manifest.json"
    registry = workspace / "registry.jsonl"
    quote = "A verified disclosure paragraph with block coordinates."
    registry.write_text(json.dumps({
        "source_unit_id": "block", "source_document_id": "canonical",
        "source_type": "text", "page": 1, "text": quote,
        "grounding": {"page": 1, "box": source["box"]},
    }) + "\n", encoding="utf-8")
    registration = json.loads(manifest.read_bytes())
    registration["documents"]["report"].update(
        registry_path="registry.jsonl", source_document_id="canonical",
        input_pins={"registry.jsonl": hashlib.sha256(registry.read_bytes()).hexdigest()},
    )
    manifest.write_text(json.dumps(registration), encoding="utf-8")
    lookup = json.loads(index.read_bytes())
    lookup["source_manifest_sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    index.write_text(json.dumps(lookup), encoding="utf-8")
    history = tmp_path / "history.sqlite"
    owner = conversation_report_owner("owner", str(uuid4()))
    citation = {"source_id": "block", "page": 1, "quote": quote}
    service = _service(root, index, history)
    answer = {"revision": 1, "citations": [citation]}
    service._save("turn", RelatedTurn(owner, "report", answer))
    service.close()
    restarted = _service(root, index, history)
    proof = restarted.source(owner, "turn", "block", 1)
    assert proof["page"] == 1 and proof["boxes"][0] == {
        "x": 0.1, "y": 0.2, "w": 0.4, "h": 0.3 - 0.2,
    }
    restarted.close()


@pytest.mark.parametrize("relocate", [False, True], ids=["original-paths", "restored-cache"])
def test_conversation_source_after_new_bundle_restart_and_rollback(tmp_path, relocate):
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
    cache = None
    if relocate:
        new_root = tmp_path / "restored"
        new_root.mkdir()
        cache = new_root / "pdf-cache"
        cache.mkdir()
        old["path"].rename(cache / f"{old['sha256']}.pdf")
        restored_baseline = new_root / "legacy"
        baseline.parent.rename(restored_baseline)
        baseline = restored_baseline / baseline.name
        restored_history = new_root / history.name
        history.rename(restored_history)
        history = restored_history

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    def database():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = database
    app.state.financial_reports = _service(
        second.parent, second, history, baseline=baseline, cache=cache,
    )
    app.state.financial_reports._save(
        "after", ExactTurn(owner, "report", {"cell": fresh}, _result("after", "new")),
    )
    path = "/api/v1/financial-reports/questions"
    headers = {"X-Conversation-Key": key}
    params = {"conversation_id": conversation, "revision": 1}
    with TestClient(app) as client:
        catalog = client.get("/api/v1/financial-reports", headers=headers).json()
        assert catalog["documents"][0]["sha256"] == fresh["sha256"]
        expected_index = hashlib.sha256(second.read_bytes()).hexdigest()
        assert catalog["catalog_release"]["exact_index_sha256"] == expected_index

        def assert_source(turn, digest):
            pdf = client.get(f"{path}/{turn}/pdf", params=params, headers=headers)
            assert pdf.status_code == 200
            assert hashlib.sha256(pdf.content).hexdigest() == digest
            source = client.get(f"{path}/{turn}/sources/cell", params=params, headers=headers)
            assert source.status_code == 200
            body = source.json()
            assert body["page"] == 1
            box = {"x": 0.1, "y": 0.2, "w": 0.4, "h": 0.1}
            assert body["boxes"][0] == pytest.approx(box)

            async def check_telegram_source():
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://testserver",
                ) as bot:
                    requested = {
                        "capability": key,
                        "conversation_id": conversation,
                        "turn_id": turn,
                        "revision": 1,
                        "document_sha256": digest,
                    }
                    reference = {"turn_id": turn, "revision": 1, "source_id": "cell", "page": 1}
                    recovered = await fetch_pdf(bot, "", requested)
                    assert hashlib.sha256(recovered).hexdigest() == digest
                    preview = await fetch_preview(bot, "", requested, reference)
                    assert preview["page"] == 1
                    assert preview["boxes"][0] == pytest.approx(box)

            asyncio.run(check_telegram_source())

        for turn in ("before", "legacy"):
            assert_source(turn, old["sha256"])
            assert client.get(f"{path}/{turn}/pdf", params=params,
                              headers={"X-Conversation-Key": other}).status_code == 404
        assert_source("after", fresh["sha256"])
        if cache is not None:
            fresh_data = fresh["path"].read_bytes()
            (cache / f"{fresh['sha256']}.pdf").write_bytes(fresh_data)
            fresh["path"].write_bytes(b"%PDF-altered")
            response = client.get(f"{path}/after/pdf", params=params, headers=headers)
            assert response.status_code == 503
            fresh["path"].write_bytes(fresh_data)
        assert client.get(f"{path}/before/pdf", params={**params, "revision": 2},
                          headers=headers).status_code == 404
        alternate = {**params, "conversation_id": other_conversation}
        other_scope = client.get(f"{path}/before/pdf", params=alternate, headers=headers)
        assert other_scope.status_code == 404
        assert client.get(f"{path}/before/sources/unknown", params=params,
                          headers=headers).status_code == 404

        app.state.financial_reports.close()
        fresh_pdf = fresh["path"]
        if cache is not None:
            # After rollback the released filesystem may also have moved.
            fresh_pdf = fresh["path"].replace(cache / f"{fresh['sha256']}.pdf")
        app.state.financial_reports = _service(
            baseline.parent, baseline, history, baseline=baseline, cache=cache,
        )
        assert_source("after", fresh["sha256"])
        assert_source("before", old["sha256"])
        assert_source("legacy", old["sha256"])
        fresh_pdf.write_bytes(b"%PDF-altered")
        assert client.get(f"{path}/after/pdf", params=params, headers=headers).status_code == 503
        if cache is not None:
            fresh_pdf.unlink()
            response = client.get(f"{path}/after/pdf", params=params, headers=headers)
            assert response.status_code == 503
    engine.dispose()
