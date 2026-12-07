import base64
import hashlib
import json
from datetime import date
from pathlib import Path
from threading import Event, Thread

import pytest
from app.api.v1.financial_reports import router
from app.core.config import Settings
from app.integrations.financial_report_selection import select_report
from app.integrations.financial_reports import FinancialReports, ReportError
from fastapi import FastAPI
from fastapi.testclient import TestClient

OWNER = {"X-Conversation-Key": "a" * 43}
OTHER = {"X-Conversation-Key": "b" * 43}
DOC = "hpg_dev3"
CELL = "table_cell-72"
BASE = "/financial-reports"
PNG = b"\x89PNG\r\n\x1a\nfixture"


@pytest.mark.parametrize("dedicated_key", ["", "financial-test-key"])
def test_worker_uses_shared_gemini_key_when_dedicated_key_is_empty(
    tmp_path, monkeypatch, dedicated_key,
):
    settings = Settings(
        financial_reports_python=tmp_path / "python",
        financial_reports_gemini_api_key=dedicated_key,
        gemini_api_key="shared-test-key",
        gemini_pool_enabled=False,
    )
    reports = FinancialReports(settings)
    monkeypatch.setattr(reports, "_root", lambda: tmp_path)

    def client(_python, _root, *, env, **_kwargs):
        assert "FINAGENT_GEMINI_POOL_CONFIG" not in env
        return env["GEMINI_API_KEY"]

    monkeypatch.setattr(
        "app.integrations.financial_reports.run_path",
        lambda _path: {"FinAgentClient": client},
    )
    assert reports._new_worker() == (dedicated_key or "shared-test-key")


def ok(**payload):
    return {"http_status": 200, "payload": payload}


class Worker:
    def __init__(self, pdf: Path, digest: str):
        self.calls = []
        self.pdf, self.digest = pdf, digest
        self.entered, self.release = Event(), Event()

    def interpret(self, document, question, context):
        self.calls.append(("interpret", document, question, context))
        if question in {"outside", "generic no source"}:
            return ok(
                action="NEEDS_SOURCE",
                document_id=DOC,
                session_id="internal-session",
                revision=1,
                message="Không có số liệu cho ngày 31/12/2035 trong báo cáo này.",
                reason=("REQUESTED_PERIOD_AFTER_SELECTED_REPORT" if question == "outside"
                        else "UNVERIFIED_SOURCE"),
                financial_answer_generated=False,
            )
        if question in {"ambiguous", "Tổng tài sản là bao nhiêu?\nHPG"}:
            return ok(
                action="CLARIFY",
                document_id=DOC,
                session_id="internal-session",
                revision=1,
                prompt="Bạn hỏi kỳ nào?",
                options=[{"id": "period", "label": "Cuối kỳ"}],
            )
        if question == "slow":
            self.entered.set()
            assert self.release.wait(5)
        if question == "worker failed":
            raise RuntimeError("private worker diagnostic")
        return ok(action="SEARCH", document_id=DOC, session_id="internal-session", revision=1)

    def resolve(self, *args):
        self.calls.append(("resolve", *args))
        return ok(action="SEARCH", document_id=DOC, session_id="internal-session", revision=2)

    def answer(self, *args):
        self.calls.append(("answer", *args))
        return ok(
            document_id=DOC,
            result={
                "status": "ANSWER_DRAFT",
                "answer_text": "210.890.145.821 đồng",
                "human_review_required": True,
                "citation_validation": {"valid": True},
                "citations": [
                    {
                        "source_id": CELL,
                        "pdf_page": 7,
                        "quote": "210.890.145.821",
                        "manifest_pdf": {"path": "private.pdf"},
                    }
                ],
            },
            review={"draft_id": "internal-draft"},
        )

    def highlight(self, *args):
        self.calls.append(("highlight", *args))
        return ok(
            status="LOCATED",
            document_id=DOC,
            draft_id="internal-draft",
            source_id=CELL,
            pdf_page=7,
            document_sha256=self.digest,
            coordinate_system="NORMALIZED_TOP_LEFT",
            boxes=[dict(left=0.5, top=0.25, right=0.75, bottom=0.5)],
            context_regions=[
                {"pdf_page": 7, "boxes": [dict(left=0.25, top=0.125, right=0.875, bottom=0.75)]}
            ],
        )

    def page_image(self, *args):
        self.calls.append(("page_image", *args))
        return ok(content_type="image/png", base64=base64.b64encode(PNG).decode())

    def pdf_info(self, *args):
        self.calls.append(("pdf_info", *args))
        return ok(document_id=DOC, path=str(self.pdf), sha256=self.digest)

    def close(self):
        self.calls.append(("close",))


@pytest.fixture
def demo(tmp_path):
    pdf = tmp_path / "assets/pdfs/report.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.7\nfixture")
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    manifest = tmp_path / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "documents": {
                    DOC: {
                        "document_id": DOC,
                        "pdf_sha256": digest,
                        "display_name": "HPG · 6 tháng 2025",
                    }
                }
            }
        ),
        encoding="utf8",
    )
    worker = Worker(pdf, digest)
    startups = []

    def start():
        startups.append(True)
        return worker

    settings = Settings(
        financial_reports_enabled=True,
        financial_reports_ai_dialogue_enabled=False,
        financial_reports_bundle=tmp_path,
    )
    app = FastAPI()
    service = FinancialReports(settings, start)
    app.state.financial_reports = service
    app.include_router(router)
    with TestClient(app) as client:
        yield client, worker, settings, startups
    service.close()


def ask(client, question="clear", headers=OWNER, **other):
    return client.post(
        f"{BASE}/questions",
        headers=headers,
        json={
            "document_id": DOC,
            "question": question,
            **other,
        },
    )


@pytest.mark.parametrize("scope_label", ["riêng", "công ty mẹ"])
def test_parent_disclosure_remains_selectable_from_normal_api_catalog(demo, scope_label):
    client, _, settings, startups = demo
    path = (
        settings.financial_reports_bundle
        / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
    )
    manifest = json.loads(path.read_text(encoding="utf8"))
    manifest["documents"][DOC]["display_name"] = "HPG · Báo cáo công ty mẹ 6 tháng 2025"
    manifest["documents"][DOC]["disclosure"] = {"source": "cafef", "report_scope": "parent"}
    path.write_text(json.dumps(manifest), encoding="utf8")
    response = client.get(BASE, headers=OWNER)
    assert response.status_code == 200
    documents = response.json()["documents"]
    assert documents[0]["catalog_scope"] == "separate"
    assert select_report(documents, f"Theo BCTC {scope_label} HPG 6 tháng 2025", None) == (
        DOC, False, None,
    )
    assert not startups


@pytest.mark.parametrize(("proof_status", "expected_date"), [
    ("valid", "2025-06-30"),
    ("explicit_date", "2025-03-31"),
    ("wrong_pdf", None),
    ("different_catalog", None),
    ("no_quote", None),
    ("invalid_date", None),
    ("publication_quote", None),
    ("mismatched_quote", None),
])
def test_catalog_selects_by_the_closing_date_from_the_pinned_index(
    demo, monkeypatch, proof_status, expected_date,
):
    client, _, settings, startups = demo
    bundle = settings.financial_reports_bundle
    manifest = bundle / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
    raw = json.loads(manifest.read_bytes())
    document = raw["documents"][DOC]
    document["display_name"] = "HPG · Báo cáo riêng bán niên 2025"
    document["disclosure"] = {"source": "cafef", "report_scope": "separate"}
    if proof_status == "explicit_date":
        document["disclosure"]["period_end"] = expected_date
    manifest.write_text(json.dumps(raw), encoding="utf8")
    manifest_hash = hashlib.sha256(manifest.read_bytes()).hexdigest()
    indexed_end = "2025-06-31" if proof_status == "invalid_date" else "2025-06-30"
    quote = {
        "no_quote": "",
        "publication_quote": "Thông tin này đã được công bố vào ngày 30/6/2025",
        "mismatched_quote": "Cho kỳ kế toán kết thúc ngày 30 tháng 9 năm 2025",
    }.get(proof_status, "Cho kỳ kế toán kết thúc ngày 30/6/2025")
    index = bundle / "exact-lookup.json"
    index.write_text(json.dumps({
        "source_manifest_sha256": "f" * 64 if proof_status == "different_catalog" else manifest_hash,
        "documents": {DOC: {
            "pdf": "assets/pdfs/report.pdf",
            "sha256": "f" * 64 if proof_status == "wrong_pdf" else document["pdf_sha256"],
            "report_period": {
                "value": {"kind": "instant", "end": indexed_end},
                "witnesses": [{
                    "kind": "CANONICAL_REPORT_COVER", "page": 1, "source_unit_id": "cover",
                    "exact_quote": quote,
                }],
            },
        }},
    }), encoding="utf8")
    service = FinancialReports(settings.model_copy(update={
        "financial_reports_exact_index": index,
        "financial_reports_exact_index_sha256": hashlib.sha256(index.read_bytes()).hexdigest(),
    }))
    monkeypatch.setattr(client.app.state, "financial_reports", service)
    response = client.get(BASE, headers=OWNER)
    assert response.status_code == 200
    documents = response.json()["documents"]
    assert documents[0].get("period_end") == expected_date
    picked, _, _ = select_report(
        documents, "Theo BCTC riêng bán niên 2025 của HPG", None, report_end=date(2025, 6, 30),
    )
    assert picked == (DOC if proof_status == "valid" else None)
    assert not startups


@pytest.mark.parametrize(("replacement_source", "replacement_end", "replaces"), [
    ("cafef", "2025-06-30", True),
    ("cafef", "2025-09-30", False),
    ("hnx", "2025-06-30", False),
])
def test_catalog_marks_only_proven_predecessors_without_removing_source_access(
    demo, replacement_source, replacement_end, replaces,
):
    client, _, settings, startups = demo
    path = settings.financial_reports_bundle / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf8"))
    original = manifest["documents"][DOC]
    original["disclosure"] = {"source": "cafef", "period_end": "2025-06-30"}
    replacement_id = "hpg_corrected"
    manifest["documents"][replacement_id] = {
        **original,
        "document_id": replacement_id,
        "pdf_sha256": "b" * 64,
        "disclosure": {
            "source": replacement_source,
            "period_end": replacement_end,
            "replaces_sha256": original["pdf_sha256"],
        },
    }
    path.write_text(json.dumps(manifest), encoding="utf8")

    response = client.get(BASE, headers=OWNER)

    assert response.status_code == 200
    documents = {row["document_id"]: row for row in response.json()["documents"]}
    assert set(documents) == {DOC, replacement_id}
    assert documents[DOC]["catalog_current"] is not replaces
    assert documents[replacement_id]["catalog_current"] is True
    assert client.app.state.financial_reports._document(DOC)["sha256"] == original["pdf_sha256"]
    assert not startups


def register_test_table(settings, content, matrix):
    workspace = settings.financial_reports_bundle / "workspace/finagent_v1_1"
    manifest_path = workspace / "configs/pilot_source_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = manifest["documents"][DOC]
    chunk = {
        "chunk_id": "c1_table-3", "page": 11, "source_type": "table",
        "block_id": "table-3", "content": content,
    }
    entry.update(source_document_id="registered-source", input_pins={})
    for field, path, raw in (
        ("chunks_path", "chunks.jsonl", json.dumps(chunk, ensure_ascii=False)),
        ("tables_path", "tables.json", json.dumps({"tables": [
            {"table_id": "table-3", "page": 11, "matrix_expanded": matrix},
        ]}, ensure_ascii=False)),
    ):
        payload = raw.encode("utf-8")
        (workspace / path).write_bytes(payload)
        entry[field] = path
        entry["input_pins"][path] = hashlib.sha256(payload).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return workspace, chunk


def test_model_passages_keep_last_row_and_headers_in_registered_table(demo):
    client, _, settings, _ = demo
    header = "<tr><td>Chỉ tiêu</td><td>Kỳ này</td><td>Đơn vị VND</td></tr>"
    last_row = "<tr><td>Tiền lãi vay đã trả</td><td>(44.072.180.824)</td><td></td></tr>"
    other_rows = "<tr><td>Tiền mặt</td><td>1.000</td><td>0</td></tr>" * 40
    table = f"<table>{header}{other_rows}{last_row}</table>"
    register_test_table(settings, table, [])
    assert table.index(last_row) > 1800
    service = client.app.state.financial_reports
    [passage] = service._registered_passages(
        {"document_id": DOC}, {"page": 11, "table_id": "table-3", "row": 41,
                              "label": "Tiền lãi vay đã trả"}, "tiền lãi vay đã trả",
    )
    assert passage["quote"] == table
    assert passage["table_id"] == "table-3"


def test_search_evidence_uses_pinned_table_hydration_and_preserves_header_rows(demo, monkeypatch):
    client, worker, settings, _ = demo
    matrix = [
        ["Chỉ tiêu", "Quý này", "Lũy kế · Đơn vị VNĐ"],
        ["Chỉ tiêu", "Năm nay", "Năm nay"],
        *[[f"Chỉ tiêu khác {i}", "127.000", "10.000"] for i in range(120)],
        ["Lợi nhuận sau thuế", "349.658.628.491", "883.528.215.713"],
    ]
    content = "<table>" + "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in matrix
    ) + "</table>"
    workspace, chunk = register_test_table(settings, content, matrix)
    monkeypatch.setattr(worker, "search", lambda *_: ok(document_id=DOC, result={
        "source_document_id": "registered-source", "top5": [dict(
            chunk, source_document_id="registered-source", content="untrusted worker excerpt",
        )],
    }), raising=False)
    service = client.app.state.financial_reports
    [passage] = service.lookup_evidence(DOC, "lợi nhuận sau thuế quý này và lũy kế")
    assert passage["table_id"] == "table-3" and passage["source_id"] == "c1_table-3"
    assert passage["row_indices"][:2] == [0, 1]
    assert passage["row_indices"][-1] == len(matrix) - 1
    assert "Quý này" in passage["quote"] and "Đơn vị VNĐ" in passage["quote"]
    assert "349.658.628.491" in passage["quote"] and "883.528.215.713" in passage["quote"]
    assert "untrusted worker excerpt" not in passage["quote"]
    assert len(passage["quote"]) <= 5_000
    (workspace / "chunks.jsonl").write_text("tampered", encoding="utf-8")
    with pytest.raises(ReportError, match="FINANCIAL_REPORT_WORKER_UNAVAILABLE"):
        service.lookup_evidence(DOC, "lợi nhuận sau thuế")


def test_owner_only_can_get_draft_image_pdf_or_use_it_as_context(demo):
    client, worker, _, startups = demo
    assert client.get(BASE, headers=OWNER).json()["documents"][0]["document_id"] == DOC
    assert startups == []
    response = ask(client)
    assert response.status_code == 200
    turn = response.json()
    assert turn["status"] == "draft"
    assert "internal-" not in response.text and "private.pdf" not in response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    turn_id = turn["turn_id"]
    path = f"{BASE}/questions/{turn_id}"
    source = f"{path}/sources/{CELL}"
    before = list(worker.calls)
    for url in (path, source, f"{path}/pdf"):
        assert client.get(url, headers=OTHER).status_code == 404
        assert client.get(url).status_code == 400
    assert ask(client, headers=OTHER, previous_turn_id=turn_id).status_code == 404
    assert client.get(f"{path}/sources/table_cell-859", headers=OWNER).status_code == 404
    assert worker.calls == before
    assert client.get(path, headers=OWNER).json() == turn
    locator = client.get(source, headers=OWNER).json()
    assert locator["page"] == 7
    assert locator["boxes"] == [{"x": 0.5, "y": 0.25, "w": 0.25, "h": 0.25}]
    assert locator["context_boxes"][0]["x"] == 0.25
    assert base64.b64decode(locator["png_base64"]) == PNG
    pdf = client.get(f"{path}/pdf", headers=OWNER)
    assert pdf.status_code == 200 and pdf.headers["Content-Type"] == "application/pdf"
    assert hashlib.sha256(pdf.content).hexdigest() == worker.digest
    worker.pdf.write_bytes(b"%PDF-1.7\nchanged")
    assert client.get(f"{path}/pdf", headers=OWNER).status_code == 503


def test_automatic_report_uses_catalog_and_keeps_context_owner_bound(demo):
    client, worker, _, startups = demo

    def auto(question, headers=OWNER, **fields):
        return client.post(
            f"{BASE}/questions", headers=headers, json={"question": question, **fields}
        )

    missing = auto("Lợi nhuận là bao nhiêu?").json()
    assert missing["status"] == "clarify" and missing["document_id"] is None
    unavailable = auto("Lợi nhuận FPT?").json()
    assert unavailable["status"] == "insufficient_evidence" and not unavailable["citations"]
    assert startups == []
    response = auto("Phải thu ngắn hạn của khách hàng Hòa Phát?")
    assert response.status_code == 200
    turn = response.json()
    assert turn["status"] == "draft" and turn["document_id"] == DOC
    source = f"{BASE}/questions/{turn['turn_id']}/sources/{CELL}"
    assert client.get(source, headers=OWNER).json()["page"] == 7
    assert client.get(source, headers=OTHER).status_code == 404

    previous = {"previous_turn_id": turn["turn_id"]}
    before = list(worker.calls)
    assert auto("Còn số đầu kỳ?", headers=OTHER, **previous).status_code == 404
    unknown = auto("Còn của Vinamilk?", **previous).json()
    assert unknown["status"] == "clarify" and unknown["document_id"] is None
    assert worker.calls == before
    assert auto("Còn số đầu kỳ?", **previous).status_code == 200
    assert worker.calls[-2] == ("interpret", DOC, "Còn số đầu kỳ?", "internal-session")
    assert auto("Tổng tài sản HPG?", **previous).status_code == 200
    assert worker.calls[-2] == ("interpret", DOC, "Tổng tài sản HPG?", None)


def test_company_reply_resumes_original_question_and_then_worker_clarification(demo):
    client, worker, _, startups = demo
    question = "Tổng tài sản là bao nhiêu?"
    result = client.post(f"{BASE}/questions", headers=OWNER, json={"question": question})
    assert result.status_code == 200
    turn = result.json()
    assert turn["status"] == "clarify" and turn["revision"] == 1
    assert turn["document_id"] is None and turn["clarification_kind"] == "report_selection"
    assert "công ty nào" in turn["answer"] and not turn["citations"]
    assert startups == []
    path = f"{BASE}/questions/{turn['turn_id']}"
    assert client.get(path, headers=OTHER).status_code == 404
    assert client.get(f"{path}/pdf", headers=OWNER).status_code == 404
    assert client.get(f"{path}/sources/{CELL}", headers=OWNER).status_code == 404

    def reply(revision, text, headers=OWNER):
        return client.post(
            f"{path}/clarify", headers=headers, json={"revision": revision, "text": text}
        )

    assert reply(1, "HPG", OTHER).status_code == 404
    unknown = reply(1, "vcb").json()
    assert unknown["status"] == "clarify" and unknown["revision"] == 2
    assert unknown["document_id"] is None and "chưa có báo cáo" in unknown["answer"]
    assert startups == []
    assert reply(1, "HPG").status_code == 409
    bound = reply(2, "HPG").json()
    assert bound["turn_id"] == turn["turn_id"] and bound["document_id"] == DOC
    assert bound["status"] == "clarify" and bound["revision"] == 3
    assert "clarification_kind" not in bound
    assert worker.calls == [("interpret", DOC, question + "\nHPG", None)]

    answer = reply(3, "Số cuối kỳ 30/06/2025").json()
    assert answer["status"] == "draft" and answer["revision"] == 4
    assert answer["turn_id"] == turn["turn_id"] and answer["document_id"] == DOC
    assert worker.calls[-2] == (
        "resolve", DOC, "internal-session", 1, None, "Số cuối kỳ 30/06/2025"
    )
    assert worker.calls[-1] == ("answer", DOC, "internal-session", 2)
    assert reply(3, "Số đầu kỳ").status_code == 409
    assert client.get(f"{path}/sources/{CELL}", headers=OWNER).json()["page"] == 7


def test_clarification_is_owner_and_revision_scoped(demo):
    client, worker, _, _ = demo
    result = ask(client, "ambiguous").json()
    assert result["status"] == "clarify" and result["revision"] == 1
    path = f"{BASE}/questions/{result['turn_id']}/clarify"
    assert (
        client.post(path, headers=OTHER, json={"revision": 1, "option_id": "period"}).status_code
        == 404
    )
    assert (
        client.post(path, headers=OWNER, json={"revision": 9, "option_id": "period"}).status_code
        == 409
    )
    assert (
        client.post(path, headers=OWNER, json={"revision": 1, "option_id": "other"}).status_code
        == 422
    )
    assert (
        client.post(path, headers=OWNER, json={"revision": 1, "option_id": "period"}).json()[
            "status"
        ]
        == "draft"
    )
    assert worker.calls == [
        ("interpret", DOC, "ambiguous", None),
        ("resolve", DOC, "internal-session", 1, "period", None),
        ("answer", DOC, "internal-session", 2),
    ]


def test_worker_is_lazy_disabled_and_failure_never_retries(demo):
    client, worker, settings, startups = demo
    settings.financial_reports_enabled = False
    assert client.get(BASE, headers=OWNER).json() == {"enabled": False, "documents": []}
    assert ask(client).status_code == 404 and startups == []
    settings.financial_reports_enabled = True
    previous = ask(client).json()["turn_id"]
    failure = ask(client, "worker failed")
    assert failure.status_code == 503 and "diagnostic" not in failure.text
    assert startups == [True]
    assert ask(client, previous_turn_id=previous).status_code == 410
    assert len([call for call in worker.calls if call[0] == "interpret"]) == 2


def test_parallel_request_does_not_duplicate_generation(demo):
    client, worker, _, _ = demo
    results = []
    thread = Thread(target=lambda: results.append(ask(client, "slow").status_code))
    thread.start()
    try:
        assert worker.entered.wait(5)
        assert ask(client).status_code == 429
    finally:
        worker.release.set()
        thread.join(5)
    assert results == [200]
    assert len([call for call in worker.calls if call[0] == "interpret"]) == 1


def test_prewarm_reports_progress_and_reuses_worker_without_generating(demo):
    client, worker, _, startups = demo
    service = client.app.state.financial_reports
    factory = service._factory
    entered, release = Event(), Event()

    def slow_start():
        entered.set()
        assert release.wait(5)
        return factory()

    service._factory = slow_start
    thread = Thread(target=service.prewarm)
    thread.start()
    try:
        assert entered.wait(5)
        assert client.get(BASE, headers=OWNER).json()["worker_startup"] == "warming"
        pending = ask(client)
        assert pending.status_code == 429
        assert pending.json()["detail"] == "FINANCIAL_REPORT_WORKER_WARMING"
    finally:
        release.set()
        thread.join(5)
    assert client.get(BASE, headers=OWNER).json()["worker_startup"] == "ready"
    assert startups == [True] and worker.calls == []
    assert ask(client).json()["status"] == "draft"
    assert startups == [True]


def test_verified_outside_period_message_without_answer_generation(demo):
    client, worker, _, _ = demo
    specific = ask(client, "outside")
    assert specific.status_code == 200
    body = specific.json()
    assert body["status"] == "insufficient_evidence" and "31/12/2035" in body["answer"]
    assert body["citations"] == [] and body["options"] == []
    generic = ask(client, "generic no source").json()
    assert generic["status"] == "insufficient_evidence" and "31/12/2035" not in generic["answer"]
    assert [call[0] for call in worker.calls] == ["interpret", "interpret"]


@pytest.mark.parametrize(("decision", "reason", "status", "expected"), [
    ("task_completion", "UNSUPPORTED_OR_AMBIGUOUS_OPERATION", "NEEDS_REVIEW", "phép tính theo đúng yêu cầu"),
    ("task_completion", "EXACT_TWO_SELECTED_NUMERIC_CELLS_REQUIRED", "NEEDS_REVIEW", "đủ hai ô số"),
    ("task_completion", "PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN", "NEEDS_REVIEW", "kỳ hoặc đơn vị"),
    ("statement_answer_selection", "REQUIRED_TABLE_NOT_PROVEN", "ABSTAIN", "đúng bảng bạn yêu cầu"),
    ("statement_answer_selection", "REQUIRED_PERIOD_NOT_PROVEN", "ABSTAIN", "đúng kỳ bạn yêu cầu"),
    ("statement_answer_selection", "PRIMARY_PRESENT_UNIT_NOT_PROVEN", "ABSTAIN", "chưa xác minh được đơn vị"),
    ("statement_answer_selection", "COMPETING_PRIMARY_SOURCE_VALUES", "NEEDS_REVIEW", "chưa chọn một số"),
])
def test_incomplete_answers_explain_backend_reason_without_publishing_rejected_numbers(
    demo, monkeypatch, decision, reason, status, expected,
):
    client, worker, _, _ = demo
    action = "NEEDS_SOURCE" if status == "ABSTAIN" else "NEEDS_REVIEW"
    monkeypatch.setattr(worker, "answer", lambda *_: ok(document_id=DOC, result={
        "status": status,
        decision: {"action": action, "reason": reason},
        "answer_text": "Chênh lệch chưa kiểm chứng là 987.654.321 đồng.",
        "citations": [{"source_id": CELL, "quote": "987.654.321", "pdf_page": 7}],
        "citation_validation": {"valid": True},
        "source_document_id": "owned-source",
        "top5": [
            {"chunk_id": "related-table", "page": 8, "content": "Một bảng liên quan."},
            {"chunk_id": "foreign-table", "document_id": "another-document",
             "page": 99, "content": "Dữ liệu khác."},
        ],
    }))
    result = ask(client).json()
    assert result["status"] == ("insufficient_evidence" if status == "ABSTAIN" else "review_required")
    assert expected in result["answer"]
    assert "1 đoạn liên quan tại trang 8" in result["answer"]
    assert "chưa được xác nhận là đáp án" in result["answer"]
    assert "987.654.321" not in result["answer"] and "99" not in result["answer"]
    assert result["citations"] == []
    assert result["candidate_sources"] == [
        {"source_id": "related-table", "page": 8, "quote": "Một bảng liên quan."},
    ]
    path = f"{BASE}/questions/{result['turn_id']}"
    assert client.get(path, headers=OWNER).json() == result
    assert client.get(path, headers=OTHER).status_code == 404
    assert client.get(f"{path}/sources/related-table", headers=OTHER).status_code == 404


def test_invalid_citations_and_unknown_reasons_do_not_become_financial_answers(demo, monkeypatch):
    client, worker, _, _ = demo
    monkeypatch.setattr(worker, "answer", lambda *_: ok(document_id=DOC, result={
        "status": "NEEDS_REVIEW", "human_review_required": True,
        "task_completion": {"action": "NEEDS_REVIEW", "reason": "private-secret-diagnostic"},
        "citation_validation": {"valid": False, "errors": [{"code": "SOURCE_ID_NOT_IN_INPUT"}]},
        "answer_text": "private-secret-diagnostic 123.456 đồng",
    }))
    invalid = ask(client).json()
    assert invalid["status"] == "review_required"
    assert "Trích dẫn" in invalid["answer"] and "chưa đạt kiểm tra nguồn" in invalid["answer"]
    assert "123.456" not in invalid["answer"] and "private-secret" not in invalid["answer"]
    assert invalid["citations"] == [] and "candidate_sources" not in invalid

    monkeypatch.setattr(worker, "answer", lambda *_: ok(document_id=DOC, result={
        "status": "NEEDS_REVIEW", "reason": "private-secret-diagnostic",
        "task_completion": {"action": "PRESERVE", "reason": "REQUIRED_PERIOD_NOT_PROVEN"},
        "citation_validation": {"valid": True}, "answer_text": "123.456 đồng",
    }))
    unknown = ask(client).json()
    assert "chưa xác minh được đáp án dự thảo" in unknown["answer"]
    assert "đúng kỳ" not in unknown["answer"] and "123.456" not in unknown["answer"]
    assert "private-secret" not in unknown["answer"]


def test_interpreter_review_explains_supported_reason_without_calling_answer(demo, monkeypatch):
    client, worker, _, _ = demo
    monkeypatch.setattr(worker, "interpret", lambda *_: ok(
        action="NEEDS_REVIEW", document_id=DOC, session_id="internal-session", revision=1,
        reason="REQUIRED_METRIC_OR_PERIOD_NOT_PROVEN", message="123.456 private text",
    ))
    result = ask(client).json()
    assert result["status"] == "review_required"
    assert "đúng chỉ tiêu và kỳ" in result["answer"] and "123.456" not in result["answer"]
    assert result["citations"] == [] and worker.calls == []
