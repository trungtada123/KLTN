"""Planned narrative protocol/session/source controls with a simulated worker."""

import base64
import hashlib
import json
from time import monotonic
from types import SimpleNamespace

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.core.config import Settings
from app.integrations.financial_query_tasks import FinancialTaskExecutor
from app.integrations.financial_reports import FinancialReports, ReportError


def narrative(ticker="AAA", **changes):
    return QueryTask.model_validate(
        {
            "task_id": "policy",
            "service": "financial",
            "operation": "narrative",
            "interpreted_question": "Which method determines the inventory cost? Cite the note.",
            "entities": [{"mention": ticker, "ticker": ticker, "entity_id": ticker}],
            "metrics": ["inventory cost method"],
            "time_scope": {"kind": "unspecified"},
            "constraints": {
                "scope": "separate",
                "table": "accounting_note",
                "exclude": ["inventory amount"],
            },
            **changes,
        }
    )


def test_note_context_includes_continuation_until_next_heading_and_page(monkeypatch):
    service = FinancialReports(Settings(financial_reports_enabled=False))
    chunks = [
        {"chunk_id": "p9-heading", "page": 9, "content": "4.1 Cơ sở lập báo cáo\nCơ sở dồn tích."},
        {"chunk_id": "p9-scope", "page": 9, "content": "Báo cáo tổng hợp các đơn vị trực thuộc."},
        {"chunk_id": "p9-currency", "page": 9, "content": "4.2 Đơn vị tiền tệ\nVND."},
        {"chunk_id": "p10-unrelated", "page": 10, "content": "Một đoạn ở trang sau."},
    ]
    monkeypatch.setattr(service, "_evidence_catalog", lambda _document: (None, {}, chunks))
    excerpts = {"p9-heading": {"source_id": "p9-heading"}}
    result = service._note_excerpts("sample", "4.1", excerpts)
    assert list(result) == ["p9-heading", "p9-scope"]
    assert result["p9-scope"]["quote"] == chunks[1]["content"]
    assert all(item["section_ref"] == "4.1" for item in result.values())


class PlannedWorker:
    def __init__(self, document, pdf, digest):
        self.document, self.pdf, self.digest = document, pdf, digest
        self.calls = []
        self.ready = {"methods": ["interpret_explicit", "answer", "highlight", "page_image"]}
        self.proposal_action = "SEARCH"
        self.valid_draft = True

    def interpret(self, *_args):
        pytest.fail("A confirmed narrative must not re-enter the worker AI classifier")

    def interpret_explicit(self, document, question):
        self.calls.append(("interpret_explicit", document, question))
        return {
            "http_status": 200,
            "payload": {
                "action": self.proposal_action,
                "document_id": document,
                "session_id": "real-session-from-worker",
                "revision": 4,
            },
        }

    def answer(self, document, session, revision):
        self.calls.append(("answer", document, session, revision))
        return {
            "http_status": 200,
            "payload": {
                "document_id": document,
                "result": {
                    "status": "ANSWER_DRAFT",
                    "answer_text": "Source-backed policy draft",
                    "human_review_required": True,
                    "citation_validation": {"valid": self.valid_draft},
                    "citations": [
                        {
                            "source_id": "policy-note",
                            "pdf_page": 3,
                            "quote": "The cost method source passage.",
                        }
                    ],
                },
                "review": {"draft_id": "real-draft-from-worker"},
            },
        }

    def highlight(self, document, draft, source):
        self.calls.append(("highlight", document, draft, source))
        return {
            "http_status": 200,
            "payload": {
                "status": "LOCATED",
                "document_id": document,
                "draft_id": draft,
                "source_id": source,
                "pdf_page": 3,
                "document_sha256": self.digest,
                "coordinate_system": "NORMALIZED_TOP_LEFT",
                "boxes": [{"left": 0.1, "top": 0.2, "right": 0.6, "bottom": 0.3}],
            },
        }

    def page_image(self, *_args):
        return {
            "http_status": 200,
            "payload": {
                "content_type": "image/png",
                "base64": base64.b64encode(b"\x89PNG\r\n\x1a\nfixture").decode(),
            },
        }

    def close(self):
        pass


@pytest.fixture
def planned_reports(tmp_path):
    services = []

    def build(ticker="AAA"):
        bundle = tmp_path / ticker
        pdf = bundle / "assets/pdfs/report.pdf"
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF-1.7\nsource-fixture")
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        document = f"report-{ticker}"
        manifest = bundle / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            json.dumps(
                {
                    "documents": {
                        document: {
                            "document_id": document,
                            "pdf_sha256": digest,
                            "display_name": f"{ticker} · H1 2025 separate",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        worker = PlannedWorker(document, pdf, digest)
        reports = FinancialReports(
            Settings(
                financial_reports_enabled=True,
                financial_reports_bundle=bundle,
                financial_reports_answer_wait_seconds=2,
            ),
            lambda: worker,
        )
        entry = {
            "sha256": digest,
            "rows": [{"scope": "separate", "day": "2025-06-30"}],
            "duration_rows": [],
            "report_period": {
                "value": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"},
                "witnesses": [
                    {
                        "kind": "CANONICAL_REPORT_COVER",
                        "page": 1,
                        "source_unit_id": "cover-heading",
                        "exact_quote": "H1 2025",
                    }
                ],
            },
        }

        def read_pdf(_record):
            data = pdf.read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("PDF pin drift")
            return data

        reports._exact = SimpleNamespace(
            documents={document: entry},
            _registered=lambda: True,
            registered_pdf=lambda selected: selected,
            pdf=read_pdf,
        )
        services.append(reports)
        return reports, worker, document, entry

    yield build
    for reports in services:
        reports.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", ["AAA", "BBB", "CCC"])
async def test_confirmed_narrative_uses_private_ticket_and_normal_answer_lifecycle(
    planned_reports, ticker
):
    reports, worker, document, _entry = planned_reports(ticker)
    requested = narrative(ticker)
    before = requested.model_dump(mode="json")
    execute = FinancialTaskExecutor(reports, "owned-conversation", monotonic() + 2)
    result = await execute(requested, {})
    assert result["status"] == "complete"
    public = result["financial"]
    assert [call[0] for call in worker.calls] == ["interpret_explicit", "answer"]
    assert worker.calls[1] == ("answer", document, "real-session-from-worker", 4)
    question = worker.calls[0][2]
    assert requested.interpreted_question in question
    assert "accounting_note" in question and "inventory amount" in question
    assert "metadata, không phải kỳ số liệu người dùng chọn" in question
    assert "01/01/2025" in question and "30/06/2025" in question
    assert "mỗi ý được hỏi thành một đoạn ngắn" in question
    assert "kèm nguồn hỗ trợ cho ý đó" in question
    assert public["revision"] == 4 and public["citations"][0]["source_id"] == "policy-note"
    assert public["request_context"]["report_context"]["used_as_numeric_period"] is False
    assert public["request_context"]["typed_time_scope"]["kind"] == "unspecified"
    assert requested.model_dump(mode="json") == before
    assert "verified_numeric" not in result


def test_planned_turn_preserves_source_owner_and_revision_acl(planned_reports):
    reports, worker, document, _entry = planned_reports()
    public = reports.ask_planned("owner", document, narrative())
    assert reports.get_turn("owner", public["turn_id"]) is public
    for owner, revision in [("other", 4), ("owner", 3)]:
        with pytest.raises(ReportError) as error:
            reports.source(owner, public["turn_id"], "policy-note", revision)
        assert error.value.status == 404
    source = reports.source("owner", public["turn_id"], "policy-note", 4)
    assert source["page"] == 3 and source["boxes"]
    assert worker.calls[-1][:3] == ("highlight", document, "real-draft-from-worker")


def test_planned_narrative_accepts_registered_cover_after_disclosure_pages(planned_reports):
    reports, worker, document, entry = planned_reports()
    entry["report_period"]["witnesses"][0]["page"] = 3

    result = reports.ask_planned("owner", document, narrative(
        time_scope={"kind": "date", "date": "2025-06-30"},
    ))

    assert result["citations"][0]["source_id"] == "policy-note"
    assert [call[0] for call in worker.calls] == ["interpret_explicit", "answer"]


@pytest.mark.parametrize(("day", "can_search"), [("2025-06-30", True), ("2024-06-30", False)])
def test_planned_narrative_with_bound_edition_searches_only_matching_end(
    planned_reports, monkeypatch, day, can_search,
):
    reports, worker, document, entry = planned_reports()
    entry.pop("report_period")
    selected = {**reports._document(document), "period_end": "2025-06-30"}
    monkeypatch.setattr(reports, "_document", lambda _identity: selected)
    searched = []

    def search(_owner, report, task):
        searched.append((report["document_id"], task.time_scope.date.isoformat()))
        return {"status": "draft"}

    monkeypatch.setattr(reports, "_search_registered_narrative", search)
    request = narrative(
        constraints={"scope": "separate", "document_id": document},
        time_scope={"kind": "date", "date": day},
    )
    if can_search:
        assert reports.ask_planned("owner", document, request)["status"] == "draft"
        assert searched == [(document, day)]
    else:
        with pytest.raises(ReportError) as error:
            reports.ask_planned("owner", document, request)
        assert error.value.code == "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH"
        assert not searched
    assert not worker.calls


@pytest.mark.parametrize(("kind", "quarter", "start", "end", "can_search", "rewritten"), [
    ("calendar_period", "III", "2026-07-01", "2026-09-30", True, False),
    ("calendar_period", "II", "2026-07-01", "2026-09-30", False, False),
    ("calendar_period", "III", "2025-07-01", "2025-09-30", False, False),
    ("calendar_period", "III", "2026-08-01", "2026-09-30", False, False),
    ("date_range", "III", "2026-07-01", "2026-09-30", True, False),
    ("date_range", "II", "2026-07-01", "2026-09-30", False, False),
    ("date_range", "III", "2026-08-01", "2026-09-30", False, False),
    ("calendar_period", "III", "2026-07-01", "2026-09-30", True, True),
    ("date_range", "II", "2026-07-01", "2026-09-30", False, True),
])
def test_bound_narrative_matches_quarter_edition_without_numeric_cover(
    planned_reports, monkeypatch, kind, quarter, start, end, can_search, rewritten,
):
    reports, worker, document, entry = planned_reports("PMS")
    entry.pop("report_period")
    entry["rows"] = []
    selected = {
        **reports._document(document),
        "period": "Báo cáo hợp nhất quý 3 2026",
        "period_end": "2026-09-30",
    }
    monkeypatch.setattr(reports, "_document", lambda _identity: selected)
    searched = []
    monkeypatch.setattr(
        reports, "_search_registered_narrative",
        lambda _owner, report, _task: searched.append(report["document_id"]) or {"status": "draft"},
    )
    original = f"Theo báo cáo hợp nhất quý {quarter}/2026 của PMS, ngày cấp là gì?"
    request = narrative(
        "PMS",
        interpreted_question="Ngày cấp là gì?" if rewritten else original,
        constraints={"scope": "consolidated", "document_id": document},
        time_scope={
            "kind": kind, "start": start, "end": end,
            **({"unit": "quarters", "expression": f"quý {quarter}/2026"}
               if kind == "calendar_period" else {}),
        },
    )
    context = {"original_question": original} if rewritten else {}
    if can_search:
        assert reports.ask_planned("owner", document, request, **context)["status"] == "draft"
        assert searched == [document]
    else:
        with pytest.raises(ReportError) as error:
            reports.ask_planned("owner", document, request, **context)
        assert error.value.code == "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH"
        assert not searched
    assert not worker.calls


def test_bound_narrative_cites_the_original_line_wrapped_text(planned_reports, monkeypatch):
    from app.integrations import financial_ai_dialogue

    reports, worker, document, entry = planned_reports()
    entry.pop("report_period")
    selected = {**reports._document(document), "period_end": "2025-06-30"}
    monkeypatch.setattr(reports, "_document", lambda _identity: selected)
    quote = "Giấy chứng nhận đăng ký doanh nghiệp được cấp lần đầu\nngày 21/10/1999."
    monkeypatch.setattr(reports, "lookup_evidence", lambda *_args: [{
        "document_id": document, "source_id": "policy-note", "page": 3, "quote": quote,
    }])
    monkeypatch.setattr(
        financial_ai_dialogue, "select_disclosure_passage",
        lambda *_args, **_kwargs: financial_ai_dialogue.DisclosureSelection(
            (financial_ai_dialogue.DisclosurePart("ngày đăng ký", "policy-note", 1, 2),),
        ),
    )
    monkeypatch.setattr(
        "app.integrations.financial_reports.registered_quote_box", lambda *_args: None,
    )
    request = narrative(constraints={"scope": "separate", "document_id": document})
    result = reports.ask_planned("owner", document, request)

    assert result["citations"] == [{"source_id": "policy-note", "page": 3, "quote": quote}]
    assert not worker.calls


@pytest.mark.parametrize("model_quote", [None, "fabricated explanation of the increase", "timeout"])
def test_bound_narrative_search_does_not_publish_an_unsupported_cause(
    planned_reports, monkeypatch, model_quote,
):
    from app.integrations import financial_ai_dialogue

    reports, worker, document, entry = planned_reports()
    entry.pop("report_period")
    selected = {**reports._document(document), "period_end": "2025-06-30"}
    monkeypatch.setattr(reports, "_document", lambda _identity: selected)
    quote = "Tiền gửi tại NHNN bao gồm quỹ dự trữ bắt buộc và tài khoản tiền gửi thanh toán."
    reference = {"source_id": "policy-note", "page": 5, "document_id": document, "quote": quote}
    monkeypatch.setattr(reports, "lookup_evidence", lambda *_a: [
        reference, {**reference, "source_id": "duplicate", "page": 7},
        {**reference, "source_id": "another-report", "document_id": "another-report"},
        {**reference, "source_id": "unrelated", "quote": "Tiền gửi của khách hàng."},
    ])
    checked = []

    def select(_settings, question, excerpts, *, timeout, **_options):
        assert timeout > 0 and excerpts[0]["source_id"] == "policy-note"
        checked.append(question)
        if model_quote == "timeout":
            raise TimeoutError
        return financial_ai_dialogue.DisclosureSelection(
            (financial_ai_dialogue.DisclosurePart(
                "nguyên nhân", "policy-note" if model_quote else None,
                2 if model_quote else None, 2 if model_quote else None,
            ),),
            ("policy-note", "duplicate", "another-report", "unrelated"),
        )

    monkeypatch.setattr(financial_ai_dialogue, "select_disclosure_passage", select)
    request = narrative(
        interpreted_question="Báo cáo có nói rõ nguyên nhân là tăng dự trữ bắt buộc không?",
        financial_search_query="quy định dự trữ bắt buộc và tiền gửi tại NHNN",
        constraints={"scope": "separate", "document_id": document},
    )
    result = reports.ask_planned("owner", document, request)

    assert checked == [request.interpreted_question] * (2 if model_quote and model_quote != "timeout" else 1)
    assert not worker.calls
    assert result["status"] == (
        "temporarily_unavailable" if model_quote else "insufficient_evidence"
    )
    assert result["financial_stop"] == (
        "analysis_unavailable" if model_quote else "insufficient_evidence"
    )
    assert not result["citations"]
    assert result["candidate_pdf_available"]
    assert result["candidate_sources"] == [{"source_id": "policy-note", "page": 5, "quote": quote}]
    assert result["report_title"] == selected["title"]
    assert result["report_period"] == selected["period"]
    assert reports.get_turn("owner", result["turn_id"])["candidate_sources"]
    with pytest.raises(ReportError) as other_owner:
        reports.source("other", result["turn_id"], "policy-note", result["revision"])
    assert other_owner.value.status == 404


@pytest.mark.parametrize("second_source", ["rate-note", None])
def test_registered_disclosure_publishes_each_supported_part_after_retry(
    planned_reports, monkeypatch, second_source,
):
    from app.integrations import financial_ai_dialogue

    reports, worker, document, entry = planned_reports()
    entry.pop("report_period")
    selected = {**reports._document(document), "period_end": "2025-06-30"}
    monkeypatch.setattr(reports, "_document", lambda _identity: selected)
    quote = "V.26 Thuế thu nhập doanh nghiệp\nThuế suất thuế TNDN là 20%.\nCó nghĩa vụ nộp thuế TNDN và thuế GTGT."
    monkeypatch.setattr(reports, "lookup_evidence", lambda *_args: [{
        "document_id": document, "source_id": "rate-note", "page": 17, "quote": quote,
    }])
    monkeypatch.setattr(reports, "_evidence_catalog", lambda *_args: (None, {}, [{
        "chunk_id": "rate-note", "page": 17,
        "content": quote + "\nV.27 Khoản thuế khác\nThuế suất 27%.",
    }]))
    monkeypatch.setattr(
        "app.integrations.financial_reports.registered_quote_box", lambda *_args: None,
    )
    requested = narrative(
        interpreted_question="Theo mục V.26, mức thuế suất là bao nhiêu, và các loại thuế nào?",
        constraints={"scope": "separate", "document_id": document, "section_ref": "V.26"},
    )
    feedback_seen = []

    def select(_settings, _question, excerpts, *, feedback, section_ref, **_options):
        assert section_ref == "V.26"
        assert excerpts[0]["quote"] == quote
        feedback_seen.append(feedback)
        return financial_ai_dialogue.DisclosureSelection((
            financial_ai_dialogue.DisclosurePart("mức thuế suất", "rate-note", 1, 2),
            financial_ai_dialogue.DisclosurePart(
                "các loại thuế", second_source if feedback else "unregistered",
                3 if not feedback or second_source else None,
                3 if not feedback or second_source else None,
            ),
        ))

    monkeypatch.setattr(financial_ai_dialogue, "select_disclosure_passage", select)
    result = reports.ask_planned("owner", document, requested)

    assert feedback_seen == [(), ({"part": 2, "code": "unknown_source_id"},)]
    assert "Thuế suất thuế TNDN là 20%." in result["answer"]
    assert result["citations"][0]["page"] == 17
    assert result["status"] == ("draft" if second_source else "partial")
    if second_source:
        assert result["citations"][0]["quote"] == quote
    else:
        assert result["coverage"]["unverified_requested_parts"] == ["các loại thuế"]
        assert "thuế GTGT" not in result["answer"]
    assert reports.has_verified_narrative("owner", document, result)
    assert not reports.has_verified_narrative("other", document, result)
    assert not reports.has_verified_narrative("owner", document, {
        **result, "answer": result["answer"].replace("20%", "25%"),
    })
    assert not reports.has_verified_narrative("owner", document, {
        **result, "citations": [{**result["citations"][0], "page": 16}],
    })
    assert not worker.calls


@pytest.mark.parametrize(
    "changes",
    [
        {"operation": "lookup"},
        {"missing_fields": ["period"]},
        {"entities": [{"mention": "BBB", "ticker": "BBB", "entity_id": "BBB"}]},
        {"constraints": {"scope": "consolidated"}},
        {"constraints": {"document_id": "another-report"}},
        {"time_scope": {"kind": "date", "date": "2035-12-31"}},
        {"time_scope": {"kind": "date_range", "start": "2025-04-01", "end": "2025-06-30"}},
    ],
)
def test_planned_api_rejects_numeric_unresolved_or_conflicting_source_constraints(
    planned_reports, changes
):
    reports, worker, document, _entry = planned_reports()
    with pytest.raises(ReportError) as error:
        reports.ask_planned("owner", document, narrative(**changes))
    assert error.value.status == 422
    assert not worker.calls


@pytest.mark.parametrize(
    "period",
    [
        {"kind": "date", "date": "2025-06-30"},
        {"kind": "date", "date": "2024-12-31"},
        {"kind": "date_range", "start": "2024-01-01", "end": "2024-06-30"},
    ],
)
def test_confirmed_numeric_period_goes_to_source_search_without_second_classifier(
    planned_reports, period
):
    reports, worker, document, _entry = planned_reports()
    requested = narrative(
        operation="lookup",
        metrics=["cash"],
        time_scope=period,
        constraints={
            "scope": "separate",
            "table": "balance_sheet",
            "row_code": "110",
            "unit": "VND",
        },
    )
    result = reports.ask_planned("owner", document, requested)
    assert worker.calls[0][0] == "interpret_explicit"
    question = worker.calls[0][2]
    assert "110" in question and "balance_sheet" in question and "VND" in question
    assert "metadata, không phải kỳ số liệu người dùng chọn" not in question
    assert result["request_context"]["typed_time_scope"] == requested.time_scope.model_dump(
        mode="json"
    )


def test_latest_lookup_search_passes_five_and_keeps_only_bound_document_hits(planned_reports):
    reports, worker, document, entry = planned_reports()
    entry.pop("report_period")
    def search(doc, question, count):
        assert (doc, question, count) == (document, "cash 30/06/2025", 5)
        matching = {"document_id": doc, "page": 7, "content": "Nguồn PDF", "chunk_id": "hit"}
        return {"http_status": 200, "payload": {"document_id": doc, "result": {
            "source_document_id": "source-a",
            "top5": [matching, {**matching, "document_id": "different"}],
        }}}

    worker.search = search
    reports.prewarm()

    assert reports.lookup_passages(document, "cash 30/06/2025") == [
        {"source_id": "hit", "page": 7, "quote": "Nguồn PDF"},
    ]


def test_typed_calculation_serializes_each_operand_and_order_before_source_reader(planned_reports):
    reports, worker, document, _entry = planned_reports()
    left = narrative(
        task_id="current",
        operation="lookup",
        metrics=["net_cash"],
        time_scope={"kind": "date_range", "start": "2025-01-01", "end": "2025-06-30"},
    )
    right = narrative(
        task_id="prior",
        operation="lookup",
        metrics=["net_cash"],
        time_scope={"kind": "date_range", "start": "2024-01-01", "end": "2024-06-30"},
    )
    requested = narrative(
        operation="calculate",
        metrics=["net_cash"],
        parameters={"formula": "subtract", "operands": ["current", "prior"]},
        depends_on=["current", "prior"],
    )
    reports.ask_planned("owner", document, requested, (left, right))
    question = worker.calls[0][2]
    assert "subtract" in question and "Toán hạng 1" in question and "Toán hạng 2" in question
    assert question.index("01/01/2025") < question.index("01/01/2024")
    assert all(call[0] != "interpret" for call in worker.calls)
    with pytest.raises(ReportError):
        reports.ask_planned("owner", document, requested, (right, left))


@pytest.mark.parametrize(
    "scope",
    [
        {"kind": "date", "date": "2025-06-30"},
        {"kind": "date_range", "start": "2025-01-01", "end": "2025-06-30"},
    ],
)
def test_explicit_narrative_period_remains_authoritative_in_worker_and_audit(
    planned_reports, scope
):
    reports, worker, document, _entry = planned_reports()
    requested = narrative(time_scope=scope)
    public = reports.ask_planned("owner", document, requested)
    actual = public["request_context"]["typed_time_scope"]
    assert actual == requested.time_scope.model_dump(mode="json")
    assert "30/06/2025" in worker.calls[0][2]
    assert public["status"] == "draft"


@pytest.mark.parametrize("failure", ["missing_cover", "hash_drift", "pdf_drift"])
def test_report_context_must_be_pinned_before_worker_ticket(planned_reports, failure):
    reports, worker, document, entry = planned_reports()
    if failure == "missing_cover":
        entry["report_period"]["witnesses"] = []
    elif failure == "hash_drift":
        entry["sha256"] = "b" * 64
    else:
        worker.pdf.write_bytes(b"%PDF-changed")
    with pytest.raises((ReportError, ValueError)):
        reports.ask_planned("owner", document, narrative())
    assert not worker.calls


@pytest.mark.parametrize("failure", ["unsupported", "non_search"])
def test_registered_narrative_survives_unsupported_or_invalid_worker_protocol(
    planned_reports, monkeypatch, failure,
):
    from app.integrations import financial_ai_dialogue

    reports, worker, document, _entry = planned_reports()
    if failure == "unsupported":
        worker.ready = {"methods": ["interpret", "answer"]}
    else:
        worker.proposal_action = "CLARIFY"

    quote = "Chi phí hàng tồn kho được tính theo phương pháp bình quân gia quyền."
    query = "phương pháp xác định giá gốc hàng tồn kho"
    searches = []

    def search(doc, text):
        searches.append((doc, text))
        return [{"document_id": doc, "source_id": "method-note", "page": 6, "quote": quote}]

    monkeypatch.setattr(reports, "lookup_evidence", search)
    monkeypatch.setattr(
        financial_ai_dialogue, "select_disclosure_passage",
        lambda *_a, **_kw: financial_ai_dialogue.DisclosureSelection((
            financial_ai_dialogue.DisclosurePart("phương pháp", "method-note", 1, 1),
        )),
    )
    monkeypatch.setattr("app.integrations.financial_reports.registered_quote_box", lambda *_a: None)
    public = reports.ask_planned("owner", document, narrative(financial_search_query=query))

    assert searches == [(document, query)]
    assert public["status"] == "draft"
    assert public["citations"] == [{"source_id": "method-note", "page": 6, "quote": quote}]
    assert reports.has_verified_narrative("owner", document, public)
    assert [call[0] for call in worker.calls] == ([] if failure == "unsupported" else ["interpret_explicit"])


def test_registered_face_value_must_be_an_unchanged_source_sentence(planned_reports, monkeypatch):
    from app.integrations import financial_ai_dialogue

    reports, _, document, entry = planned_reports()
    entry.pop("report_period")
    selected = {**reports._document(document), "period_end": "2025-06-30"}
    monkeypatch.setattr(reports, "_document", lambda _identity: selected)
    quote = "V.19 Cổ phiếu\nMệnh giá cổ phiếu đang lưu hành: 10.000 đồng"
    monkeypatch.setattr(reports, "lookup_evidence", lambda *_args: [{
        "document_id": document, "source_id": "share-note", "page": 16, "quote": quote,
    }])
    monkeypatch.setattr(reports, "_evidence_catalog", lambda *_args: (None, {}, [{
        "chunk_id": "share-note", "page": 16, "content": quote,
    }]))
    monkeypatch.setattr("app.integrations.financial_reports.registered_quote_box", lambda *_args: None)
    monkeypatch.setattr(financial_ai_dialogue, "select_disclosure_passage", lambda *_a, **_kw:
        financial_ai_dialogue.DisclosureSelection((
            financial_ai_dialogue.DisclosurePart("mệnh giá", "share-note", 2, 2),
        )))
    request = narrative(interpreted_question="Theo mục V.19, mệnh giá cổ phiếu đang lưu hành là bao nhiêu?",
                        constraints={"scope": "separate", "document_id": document, "section_ref": "V.19"})
    result = reports.ask_planned("owner", document, request)
    assert reports.has_verified_narrative("owner", document, result)
    assert not reports.has_verified_narrative("owner", document, {
        **result, "answer": result["answer"].replace("10.000", "100.000"),
    })
    assert not reports.has_verified_narrative("owner", document, {
        **result, "citations": [{**result["citations"][0], "page": 17}],
    })


def test_invalid_worker_citation_does_not_publish_a_draft(planned_reports):
    reports, worker, document, _entry = planned_reports()
    worker.valid_draft = False
    assert reports.ask_planned("owner", document, narrative())["status"] == "review_required"
    assert all(call[0] != "interpret" for call in worker.calls)
