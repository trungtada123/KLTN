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


@pytest.mark.parametrize("failure", ["unsupported", "non_search", "invalid_citation"])
def test_worker_protocol_or_validation_failure_never_falls_back_to_classifier_or_fake_draft(
    planned_reports, failure
):
    reports, worker, document, _entry = planned_reports()
    if failure == "unsupported":
        worker.ready = {"methods": ["interpret", "answer"]}
    elif failure == "non_search":
        worker.proposal_action = "CLARIFY"
    else:
        worker.valid_draft = False
    if failure == "invalid_citation":
        assert reports.ask_planned("owner", document, narrative())["status"] == "review_required"
    else:
        with pytest.raises(ReportError) as error:
            reports.ask_planned("owner", document, narrative())
        assert error.value.status == 503
    assert all(call[0] != "interpret" for call in worker.calls)
