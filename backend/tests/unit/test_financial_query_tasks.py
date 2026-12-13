"""Typed adapter controls with simulated worker; not live provider quality tests."""

import asyncio
from copy import deepcopy
from datetime import UTC, date, datetime
from threading import Event, Lock
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from app.api.v1.query import (
    FinancialFollowup,
    QueryRequest,
    QueryResponse,
    _guard_worker_clarification,
    _resume_verified_financial_comparison,
)
from app.contexts.query.application.financial_accounting_intent import (
    bind_explicit_accounting_question,
)
from app.contexts.query.application.query_plan import QueryPlan, QueryTask
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable
from app.integrations.financial_query_tasks import (
    FinancialTaskExecutor,
    _bind_document,
    _calculation_targets,
)
from app.integrations.financial_reports import ReportError, report_wait


def cell(source="cell-a", day="2025-06-30", **changes):
    return {
        "source_id": source,
        "quote": "1.200",
        "day": day,
        "duration_months": 6,
        "unit": "vnd",
        "scope": "separate",
        "code": "50",
        "statement": "cash_flow",
        "label": "Cash movement",
        "heading": "Báo cáo lưu chuyển tiền tệ riêng",
        "page": 5,
        "table_id": "table-cash",
        "row": 8,
        "col": 3,
        **changes,
    }


def test_ordered_operands_accept_unique_aliases_and_reject_different_metrics():
    ratio = QueryTask(
        task_id="ratio", service="financial", operation="calculate", interpreted_question="Tính tỷ trọng",
        metrics=["Tổng nợ phải trả", "Nợ ngắn hạn"], time_scope={"kind": "date", "date": "2025-06-30"},
        parameters={"formula": "percent_of_total", "operands": ["I. Nợ ngắn hạn", "A. Nợ phải trả"]},
    )
    assert [target.metrics[0] for target in _calculation_targets(ratio)] == ["Nợ ngắn hạn", "Tổng nợ phải trả"]
    ratio.parameters.operands[1] = "Nợ dài hạn"
    assert _calculation_targets(ratio) == []


class Exact:
    def __init__(self, entries):
        self.documents = entries
        self.valid = True
        self.pdf_reads = 0

    def _registered(self):
        return self.valid

    def registered_pdf(self, document):
        assert self.documents[document["document_id"]]["sha256"] == document["sha256"]
        return document

    def pdf(self, _document):
        self.pdf_reads += 1
        return b"%PDF-simulated-pin-verification"


class Reports:
    def __init__(self, ticker="AAA", rows=None):
        self.settings = SimpleNamespace(
            financial_reports_answer_wait_seconds=3, financial_reports_targeted_retry=False,
        )
        self.document = {
            "document_id": f"report-{ticker}",
            "ticker": ticker,
            "sha256": "a" * 64,
            "status": "ready",
        }
        self.documents = [self.document]
        self._exact = Exact(
            {
                self.document["document_id"]: {
                    "sha256": "a" * 64,
                    "rows": [],
                    "duration_rows": rows if rows is not None else [cell()],
                    "report_period": {
                        "value": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"},
                        "witnesses": [{
                            "kind": "CANONICAL_REPORT_COVER", "page": 1,
                            "source_unit_id": "cover", "exact_quote": "Sáu tháng đầu năm 2025",
                        }],
                    },
                }
            }
        )
        self.calls = []
        self.outputs = []
        self.error = None
        self.entered = Event()
        self.wait_for_stop = False
        self.delay = 0
        self.active = 0
        self.maximum_active = 0
        self.guard = Lock()

    def catalog(self):
        return {"documents": deepcopy(self.documents)}

    def ask(self, owner, document_id, question, previous):
        waiting = report_wait.get()
        assert waiting is not None
        self.calls.append((owner, document_id, question, previous, waiting))
        self.entered.set()
        if self.wait_for_stop:
            waiting[1].wait(2)
            raise ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT")
        if self.error:
            raise self.error
        with self.guard:
            self.active += 1
            self.maximum_active = max(self.maximum_active, self.active)
        try:
            sleep(self.delay)
            return deepcopy(self.outputs.pop(0) if self.outputs else self.public())
        finally:
            with self.guard:
                self.active -= 1

    def ask_planned(self, owner, document_id, requested, operands=(), *, original_question=None):
        from app.contexts.query.application.domain_requests import financial_question_from_task

        question = financial_question_from_task(requested)
        if operands:
            question += "\nGiữ nguyên thứ tự. Phép tính: " + requested.parameters.formula
            for operand in operands:
                question += "\n" + financial_question_from_task(operand)
        return self.ask(owner, document_id, question, None)

    def public(self, source="cell-a", quote="1.200", **changes):
        return {
            "turn_id": "worker-turn",
            "revision": 2,
            "document_id": self.document["document_id"],
            "status": "draft",
            "answer": "Worker prose is not an arithmetic input: 999999",
            "citations": [{"source_id": source, "quote": quote}],
            "options": [],
            **changes,
        }


def task(ticker="AAA", **changes):
    return QueryTask.model_validate(
        {
            "task_id": "lookup-a",
            "service": "financial",
            "operation": "lookup",
            "interpreted_question": "Read the requested cash-flow line.",
            "entities": [{"mention": ticker, "ticker": ticker, "entity_id": ticker}],
            "metrics": ["Cash movement"],
            "time_scope": {"kind": "date_range", "start": "2025-01-01", "end": "2025-06-30"},
            "constraints": {
                "scope": "separate",
                "table": "cash_flow",
                "row_code": "50",
                "unit": "đồng",
            },
            **changes,
        }
    )


def executor(reports, seconds=3):
    return FinancialTaskExecutor(
        reports, "conversation:owned:hashed-capability", monotonic() + seconds
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metric", "expected", "rule"),
    [("inventory", "net", {}), ("inventory", "gross", {"row_code": "141"}),
     ("fixed_assets", "fixed", {})],
)
async def test_latest_balance_sheet_totals_resolve_registered_rows(metric, expected, rule):
    reports = Reports()
    scope = {
        "duration_months": None, "statement": "statement_of_financial_position",
        "heading": "Bảng cân đối kế toán riêng",
    }
    rows = [
        cell("net", label="Hàng tồn kho", code="140", **scope),
        cell("gross", label="Hàng tồn kho", code="141", **scope),
        cell("fixed", label="Tài sản cố định", code="220", **scope),
        cell("tangible", label="Tài sản cố định hữu hình", code="221", **scope),
    ]
    entry = reports._exact.documents[reports.document["document_id"]]
    entry.update(rows=rows, duration_rows=[])
    def publish(_owner, _document, source_id, **_options):
        return reports.public(source_id)

    reports.answer_registered_cell = publish
    result = await executor(reports)(task(
        metrics=[metric], time_scope={"kind": "latest_available"}, constraints=rule,
        interpreted_question="Tra chỉ tiêu cuối kỳ",
    ), {})
    assert result["status"] == "complete"
    assert result["verified_numeric"]["source_id"] == expected
    assert not reports.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("current_separate", [False, True])
async def test_unspecified_latest_scope_is_only_ambiguous_at_the_newest_date(current_separate):
    reports = Reports("BBB")
    base = reports.document
    older = {**base, "document_id": "separate-edition", "sha256": "b" * 64}
    reports.documents = [older, base]
    closing = "2026-09-30"
    common = {
        "label": "Hàng tồn kho", "code": "140", "duration_months": None,
        "statement": "statement_of_financial_position",
    }
    reports._exact.documents = {
        base["document_id"]: {"sha256": base["sha256"], "rows": [
            cell("latest", closing, scope="consolidated", **common),
        ]},
        older["document_id"]: {"sha256": older["sha256"], "rows": [
            cell("separate", closing if current_separate else "2025-06-30", scope="separate", **common),
        ]},
    }
    reports.answer_registered_cell = lambda _owner, document_id, source_id, **_options: (
        reports.public(source_id, document_id=document_id)
    )
    result = await executor(reports)(task(
        ticker="BBB", time_scope={"kind": "latest_available"},
        constraints={}, metrics=["inventory"], interpreted_question="Hàng tồn kho cuối kỳ",
    ), {})
    if current_separate:
        assert result["warnings"] == ["financial_latest_source_ambiguous"]
    else:
        assert result["verified_numeric"]["source_id"] == "latest"
        assert result["verified_numeric"]["scope"] == "consolidated"
    assert not reports.calls


@pytest.mark.asyncio
async def test_grouped_lookup_publishes_each_row_from_unpinned_current_edition():
    reports = Reports("BBB")
    doc = {**reports.document, "period": "Báo cáo hợp nhất quý 3 2026", "period_end": "2026-09-30"}
    older = {**doc, "document_id": "older", "period": "Báo cáo hợp nhất 6 tháng 2025",
             "period_end": "2025-06-30"}
    reports.documents = [older, doc]
    reports._exact.documents[older["document_id"]] = {"sha256": older["sha256"], "rows": [
        cell("old-asset", older["period_end"], label="Tổng tài sản", code="270", duration_months=None,
             statement="statement_of_financial_position"),
    ]}
    entry = reports._exact.documents[doc["document_id"]]
    entry["report_period"] = None
    entry["duration_rows"] = []
    entry["rows"] = [
        cell(identity, doc["period_end"], label=label, code=code, scope="consolidated",
             duration_months=None, statement="statement_of_financial_position")
        for identity, label, code in [
            ("asset", "Tổng tài sản", "280"), ("inventory", "Hàng tồn kho", "140"),
            ("gross-inventory", "Hàng tồn kho", "141"), ("fixed", "Tài sản cố định", "220"),
        ]
    ]
    reports.answer_registered_cell = lambda _owner, document_id, source_id, **_options: (
        reports.public(source_id, document_id=document_id)
    )
    question = "Theo BCTC hợp nhất quý III/2026 của BBB, tổng tài sản, hàng tồn kho và tài sản cố định là bao nhiêu?"
    for question, window in [
        (question, {"kind": "date", "date": "2026-09-30"}),
        ("Tài sản, tồn kho và tài sản cố định của BBB?", {"kind": "latest_available"}),
    ]:
        result = await FinancialTaskExecutor(
            reports, "conversation:owned:hashed-capability", monotonic() + 3,
            as_of=date(2026, 12, 7), original_question=question,
        )(task(
            ticker="BBB", interpreted_question=question,
            metrics=["total_assets", "inventory", "fixed_assets"],
            time_scope=window, constraints={"scope": "consolidated"},
        ), {})
        assert result["status"] == "complete"
        assert result["publication_validation"]["source_ids"] == ["asset", "inventory", "fixed"]
        assert {proof["document_id"] for proof in result["verified_numerics"]} == {doc["document_id"]}
        assert not reports.calls


@pytest.mark.asyncio
async def test_newest_balance_row_is_not_hidden_by_an_older_plain_label():
    reports = Reports("BBB")
    newer = {**reports.document, "document_id": "newer", "period_end": "2026-09-30"}
    reports.documents.append(newer)
    reports._exact.documents[reports.document["document_id"]].update(
        rows=[cell("old", label="Tổng tài sản", code="270", duration_months=None)],
        duration_rows=[],
    )
    reports._exact.documents[newer["document_id"]] = {"sha256": newer["sha256"], "rows": [
        cell("new", "2026-09-30", label="TỔNG CỘNG TÀI SẢN<br>(280 = 100 + 200)",
             scope="consolidated", code="280", duration_months=None),
    ]}
    reports.answer_registered_cell = lambda _owner, document_id, source_id, **_options: (
        reports.public(source_id, document_id=document_id)
    )
    result = await FinancialTaskExecutor(
        reports, "owned", monotonic() + 3, as_of=date(2026, 12, 7),
    )(task(ticker="BBB", metrics=["total_assets"], constraints={},
           time_scope={"kind": "latest_available"}), {})
    assert result["verified_numeric"]["source_id"] == "new"
    assert result["financial"]["citations"][0]["source_id"] == "new"
    assert not reports.calls


@pytest.mark.asyncio
async def test_undated_profit_asks_which_interval_when_two_columns_share_the_close():
    reports = Reports("BBB", rows=[
        cell("quarter", "2026-09-30", label="Lợi nhuận sau thuế", code="60", statement="income",
             duration_months=3, period_start="2026-07-01"),
        cell("year-to-date", "2026-09-30", label="Lợi nhuận sau thuế", code="60", statement="income",
             duration_months=9, period_start="2026-01-01"),
    ])
    result = await FinancialTaskExecutor(
        reports, "owned", monotonic() + 3, as_of=date(2026, 12, 7),
    )(task(ticker="BBB", metrics=["aftertax_profit"], constraints={},
           time_scope={"kind": "latest_available"}), {})
    assert result["warnings"] == ["financial_latest_period_ambiguous"]
    assert "01/07/2026" in result["answer"] and "lũy kế" in result["answer"]
    assert "verified_numeric" not in result
    assert not reports.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "expected"), [
    ("latest_available", "new"), ("date", "old"),
])
async def test_report_overview_returns_same_edition_verified_cells_only(kind, expected):
    reports = Reports("BBB")
    reports.documents = [
        {**reports.document, "document_id": "old", "period_end": "2025-06-30"},
        {**reports.document, "document_id": "new", "period_end": "2025-09-30"},
    ]
    reports._exact.documents = {}
    for doc in reports.documents:
        doc_id, closing = doc["document_id"], doc["period_end"]
        month = date.fromisoformat(closing).month
        reports._exact.documents[doc_id] = {
            "sha256": doc["sha256"],
            "report_period": {"value": {"start": "2025-01-01", "end": closing}},
            "rows": [
                cell(f"{doc_id}-asset", closing, label="Tổng tài sản", code="270",
                     duration_months=None, statement="statement_of_financial_position"),
                cell(f"{doc_id}-liability", closing, label="Nợ phải trả", code="300",
                     duration_months=None, statement="statement_of_financial_position"),
            ],
            "duration_rows": [
                cell(f"{doc_id}-profit", closing, label="Lợi nhuận sau thuế", code="60",
                     duration_months=month, statement="income"),
                cell(f"{doc_id}-quarter", closing, label="Lợi nhuận sau thuế", code="60",
                     duration_months=3, period_start=f"2025-{month - 2:02d}-01",
                     statement="income"),
            ],
        }
    def publish(_owner, document_id, source_id, **_options):
        return reports.public(source_id, document_id=document_id)

    reports.answer_registered_cell = publish
    window = {"kind": kind}
    if kind == "date":
        window["date"] = "2025-06-30"
    result = await executor(reports)(task(
        ticker="BBB", operation="report_overview", metrics=[], time_scope=window,
        constraints={}, interpreted_question="Tổng quan BCTC của BBB",
    ), {})
    assert result["status"] == "partial"
    assert all(c["document_id"] == expected for c in result["source_turns"])
    assert result["publication_validation"]["source_ids"] == [
        f"{expected}-asset", f"{expected}-liability", f"{expected}-profit",
    ]
    assert "chưa xác minh được doanh thu thuần" in result["answer"].casefold()
    assert not reports.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("have_previous_report", [True, False])
async def test_explicit_balance_comparison_uses_each_report_edition(have_previous_report):
    reports = Reports()
    name = "Tiền và các khoản tương đương tiền"
    latest, previous = "2025-09-30", "2025-06-30"
    scopes = {"scope": "consolidated", "statement": "statement_of_financial_position",
              "heading": "Báo cáo tình hình tài chính hợp nhất", "duration_months": None,
              "code": "110", "label": name}
    current_doc = {**reports.document, "period": "Báo cáo hợp nhất quý III 2025", "period_end": latest}
    older_doc = {**current_doc, "document_id": "earlier-edition", "sha256": "b" * 64,
                 "period": "Báo cáo hợp nhất 6 tháng 2025", "period_end": previous}
    records = {
        current_doc["document_id"]: [cell("latest", latest, quote="300", **scopes),
                                     cell("wrong-edition", previous, quote="990", **scopes)],
        older_doc["document_id"]: [cell("earlier", previous, quote="340", **scopes)],
    }
    reports.documents = [current_doc, older_doc] if have_previous_report else [current_doc]
    reports._exact.documents = {
        doc["document_id"]: {"sha256": doc["sha256"], "rows": records[doc["document_id"]],
                             "report_period": {"value": {"end": doc["period_end"]}}}
        for doc in reports.documents
    }
    visited = []

    def publish(_owner, document_id, source_id, **_options):
        visited.append(source_id)
        row = next(row for row in records[document_id] if row["source_id"] == source_id)
        return reports.public(source_id, row["quote"], document_id=document_id)

    reports.answer_registered_cell = publish
    question = f"{name} của AAA cuối tháng 6 đến cuối tháng 9 thay đổi bao nhiêu? Đối chiếu hai báo cáo."
    service = FinancialTaskExecutor(reports, "owned", monotonic() + 3, original_question=question)
    request = task(operation="calculate", metrics=[name], interpreted_question=question,
                   constraints={"scope": "consolidated"},
                   parameters={"formula": "subtract", "comparison": "difference", "operands": [latest, previous]},
                   time_scope={"kind": "comparison", "intervals": [{"date": latest}, {"date": previous}]})

    result = await service(request, {})

    if have_previous_report:
        assert visited == ["latest", "earlier"]
        assert result["status"] == "complete" and result["calculation"]["value"] == "-40"
    else:
        assert visited == ["latest"]
        assert result["status"] == "partial" and "calculation" not in result


def test_current_cafef_revision_binds_by_default_and_old_id_remains_addressable():
    reports = Reports()
    previous = reports.document
    previous.update(
        provenance="cafef", period="Báo cáo riêng 6 tháng 2025", period_end="2025-06-30",
    )
    successor = {
        **previous, "document_id": "report-successor", "sha256": "b" * 64,
        "replaces_sha256": previous["sha256"],
    }
    reports.documents.append(successor)
    reports._exact.documents[successor["document_id"]] = {
        **reports._exact.documents[previous["document_id"]], "sha256": successor["sha256"],
    }
    lookup = task(interpreted_question="Đọc số của AAA")
    assert _bind_document(reports, lookup) == (successor, "")
    pinned = lookup.model_copy(update={"constraints": lookup.constraints.model_copy(
        update={"document_id": previous["document_id"]},
    )})
    assert _bind_document(reports, pinned) == (previous, "")

    successor["provenance"] = "hnx"
    assert _bind_document(reports, lookup) == (None, "financial_report_ambiguous")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selection", "correct_in_results", "expected"),
    [
        ("nhnn-2025", True, "82000000"), ("nhnn-2024", True, "82000000"),
        ("customer-deposits", True, "82000000"), ("model-outage", True, "82000000"),
        ("nhnn-2024", False, None), ("customer-deposits", False, None),
    ],
)
async def test_search_fallback_checks_the_cell_chosen_by_ai(
    monkeypatch, selection, correct_in_results, expected,
):
    from app.integrations import financial_ai_dialogue

    reports = Reports("TCB", rows=[])
    document = reports.document["document_id"]
    label = 'Tiền gửi tại Ngân hàng Nhà nước Việt Nam<br>("NHNN")'
    rows = [
        cell("nhnn-2025", "2025-12-31", label=label, quote="82.000.000", col=2),
        cell("nhnn-2024", "2024-12-31", label=label, quote="54.000.000", col=3),
        cell(
            "customer-deposits", "2025-12-31", label="Tiền gửi của khách hàng",
            quote="618.000.000", row=9, col=2,
        ),
    ]
    if not correct_in_results:
        rows.pop(0)
    for row in rows:
        row.update(
            duration_months=None, unit="million_vnd", scope="consolidated",
            table_id="table-financial-position", page=11,
        )
    reports._exact.documents[document]["rows"] = rows
    search_calls, selected_options = [], []

    def search(document_id, query):
        search_calls.append((document_id, query))
        return [{"table_id": "table-financial-position", "quote": "Full table.", "page": 11}]

    def select(_settings, question, context, candidates, _passages, *, timeout):
        assert question == "tiền gửi NHNN 31/12/2025 TCB"
        assert context["time_scope"]["date"] == "2025-12-31"
        assert timeout > 0
        selected_options.append({item["source_id"] for item in candidates})
        if selection == "model-outage":
            raise TimeoutError
        return selection

    def publish(_owner, document_id, source_id, **_options):
        assert document_id == document
        selected = next(row for row in rows if row["source_id"] == source_id)
        return reports.public(source=source_id, quote=selected["quote"])

    reports.lookup_evidence = search
    reports.answer_registered_cell = publish
    monkeypatch.setattr(financial_ai_dialogue, "select_lookup_cell", select)
    request = task(
        "TCB", interpreted_question="tiền gửi NHNN 31/12/2025 TCB",
        financial_search_query="tiền gửi tại ngân hàng nhà nước Việt Nam",
        metrics=["Tiền gửi NHNN"], time_scope={"kind": "date", "date": "2025-12-31"},
        constraints={"scope": "consolidated"},
    )

    result = await FinancialTaskExecutor(
        reports, "owned", monotonic() + 3, original_question=request.interpreted_question,
    )(request, {})

    assert search_calls[0] == (document, request.financial_search_query)
    assert selected_options[0] == {item["source_id"] for item in rows}
    assert not reports.calls
    if expected is None:
        assert result["status"] == "review_required"
        assert not result.get("verified_numeric") and not result.get("financial")
    else:
        assert result["status"] == "complete"
        assert result["verified_numeric"]["value"] == expected
        assert result["financial"]["citations"][0]["source_id"] == "nhnn-2025"
        if selection == "model-outage":
            assert result["financial"]["request_context"]["source_recovery"].endswith(
                "during_ai_outage"
            )
        if selection in {"nhnn-2024", "customer-deposits"}:
            assert result["financial"]["request_context"]["rejected_cell"] == {
                "source_id": selection, "reason": "cell_does_not_match_request",
            }


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_unconfirmed_lookup_retains_related_text_and_excludes_wrong_cell(
    monkeypatch, interrupted,
):
    from app.integrations import financial_ai_dialogue

    reports = Reports("TCB", rows=[])
    document_id = reports.document["document_id"]
    reports._exact.documents[document_id]["report_period"]["value"]["end"] = "2025-12-31"
    reports._exact.documents[document_id]["rows"] = [
        cell(
            "prior-nhnn", "2024-12-31", label="Tiền gửi tại Ngân hàng Nhà nước Việt Nam",
            duration_months=None, scope="consolidated", unit="million_vnd", page=11,
        ),
    ]
    related = {
        "source_id": "nhnn-note", "page": 47, "document_id": document_id,
        "quote": "Tiền gửi tại Ngân hàng Nhà nước Việt Nam bao gồm quỹ dự trữ bắt buộc.",
    }
    reports.lookup_evidence = lambda *_args: [
        {"source_id": "prior-table", "table_id": "table-cash", "page": 11, "quote": "Prior."},
        related,
    ]

    def select(*_args, **_kwargs):
        if interrupted:
            raise GeminiUnavailable("test interruption")
        return financial_ai_dialogue.EvidenceSelection(
            "prior-nhnn", related_source_ids=("nhnn-note", "prior-table"),
        )

    def save(owner, document, _request, passages, answer, **options):
        assert owner == "owned" and document == document_id
        assert passages == [related]
        assert options["financial_stop"] == expected_stop
        assert options["selected_ids"] == (None if interrupted else ["nhnn-note", "prior-table"])
        return {"candidate_sources": passages, "citations": [], "answer": answer}

    expected_stop = "analysis_unavailable" if interrupted else "insufficient_evidence"
    reports.save_related_evidence = save
    monkeypatch.setattr(financial_ai_dialogue, "select_lookup_cell", select)
    request = task(
        "TCB", metrics=["Tiền gửi tại Ngân hàng Nhà nước Việt Nam"],
        time_scope={"kind": "date", "date": "2025-12-31"},
        constraints={"scope": "consolidated"},
    )
    result = await FinancialTaskExecutor(reports, "owned", monotonic() + 3)(request, {})

    assert result["financial_stop"] == expected_stop
    assert result["financial"]["candidate_sources"] == [related]
    assert not result["financial"]["citations"] and "verified_numeric" not in result
    if not interrupted:
        assert "cột 31/12/2024" in result["answer"]


@pytest.mark.asyncio
async def test_missing_compact_report_metadata_allows_search_only(monkeypatch):
    from app.integrations import financial_ai_dialogue, financial_query_tasks

    reports = Reports("TCB", rows=[])
    document = reports.document["document_id"]
    reports._exact.documents[document].pop("report_period")
    source = cell(
        "nhnn", "2025-12-31", label='Tiền gửi tại Ngân hàng Nhà nước Việt Nam<br>("NHNN")',
        quote="82.000.000", scope="consolidated", unit="million_vnd", duration_months=None,
        period_status="VERIFIED",
    )
    searches = []
    reports.lookup_evidence = lambda doc, query: (
        searches.append(doc) or [{"table_id": "table-cash", "quote": "Registered table."}]
    )
    reports.answer_registered_cell = lambda *_args, **_kwargs: reports.public("nhnn", "82.000.000")
    monkeypatch.setattr(financial_query_tasks, "registered_source_rows", lambda *_args: [source])
    monkeypatch.setattr(financial_ai_dialogue, "select_lookup_cell", lambda *_a, **_kw: "nhnn")
    request = task(
        "TCB", metrics=["Tiền gửi NHNN"], time_scope={"kind": "date", "date": "2025-12-31"},
        constraints={"scope": "consolidated"},
    )

    result = await executor(reports)(request, {})

    assert searches == [document]
    assert result["verified_numeric"]["source_id"] == "nhnn"
    assert result["financial"]["citations"][0]["source_id"] == "nhnn"


@pytest.mark.asyncio
async def test_latest_lookup_search_preserves_scope_and_as_of(monkeypatch):
    from app.integrations import financial_ai_dialogue

    reports = Reports("TCB", rows=[])
    document = reports.document["document_id"]
    label = 'Tiền gửi tại Ngân hàng Nhà nước Việt Nam<br>("NHNN")'
    reports._exact.documents[document]["rows"] = [
        cell(
            source, day, label=label, quote=quote, duration_months=None,
            scope="consolidated", unit="million_vnd",
        )
        for source, day, quote in (
            ("latest", "2025-12-31", "82.000.000"),
            ("prior", "2024-12-31", "54.000.000"),
            ("future", "2026-12-31", "99.000.000"),
        )
    ]
    reports.lookup_evidence = lambda *_args: [{"table_id": "table-cash", "quote": "Table."}]
    reports.answer_registered_cell = lambda *_args, **_kwargs: reports.public(
        "latest", "82.000.000",
    )
    chosen_days = []

    def select(_settings, _question, context, _candidates, _passages, *, timeout):
        chosen_days.append(context["time_scope"]["date"])
        return "latest"

    monkeypatch.setattr(financial_ai_dialogue, "select_lookup_cell", select)
    request = task(
        "TCB", metrics=["Tiền gửi NHNN"], time_scope={"kind": "latest_available"},
        constraints={"scope": "consolidated"},
    )
    result = await FinancialTaskExecutor(
        reports, "owned", monotonic() + 3, as_of=date(2026, 6, 30),
    )(request, {})

    assert chosen_days == ["2025-12-31"]
    assert result["status"] == "complete"
    assert result["verified_numeric"]["source_id"] == "latest"
    assert result["financial"]["request_context"]["resolved_date"] == "2025-12-31"
    assert "báo cáo hợp nhất" in result["answer"]


@pytest.mark.asyncio
async def test_related_search_hit_cannot_hide_a_registered_candidate(monkeypatch):
    from app.integrations import financial_ai_dialogue

    reports = Reports("TCB", rows=[])
    document = reports.document["document_id"]
    source = cell(
        "nhnn", "2025-12-31", label='Tiền gửi tại Ngân hàng Nhà nước Việt Nam<br>("NHNN")',
        quote="82.000.000", scope="consolidated", unit="million_vnd", duration_months=None,
    )
    reports._exact.documents[document]["rows"] = [source]
    reports.lookup_evidence = lambda *_args: [
        {"table_id": "table-risk", "quote": "Related disclosure", "page": 94}
    ]
    reports._registered_passages = lambda *_args: [
        {"table_id": "table-cash", "quote": "Source table with headers", "page": source["page"]}
    ]
    reports.answer_registered_cell = lambda *_args, **_kw: reports.public("nhnn", "82.000.000")

    def select(_settings, _question, _context, candidates, passages, *, timeout):
        assert candidates[0]["source_id"] == "nhnn"
        assert [item["table_id"] for item in passages] == ["table-cash", "table-risk"]
        return "nhnn"

    monkeypatch.setattr(financial_ai_dialogue, "select_lookup_cell", select)
    result = await executor(reports)(task(
        "TCB", metrics=["Tiền gửi NHNN"], time_scope={"kind": "date", "date": "2025-12-31"},
        constraints={"scope": "consolidated"},
    ), {})
    assert result["status"] == "complete"
    assert result["verified_numeric"]["source_id"] == "nhnn"


@pytest.mark.asyncio
async def test_calculation_rechecks_recovered_operands_without_literal_names(monkeypatch):
    from app.integrations import financial_ai_dialogue

    reports = Reports("TCB", rows=[])
    document = reports.document["document_id"]
    label = 'Tiền gửi tại Ngân hàng Nhà nước Việt Nam<br>("NHNN")'
    rows = {
        "current": cell(
            "current", "2025-12-31", label=label, quote="82.162.772",
            scope="consolidated", unit="million_vnd", duration_months=None,
        ),
        "prior": cell(
            "prior", "2024-12-31", label=label, quote="54.353.153",
            scope="consolidated", unit="million_vnd", duration_months=None,
        ),
    }
    reports._exact.documents[document]["rows"] = list(rows.values())
    reports.lookup_evidence = lambda *_a: [{"table_id": "table-cash", "quote": "Table."}]
    reports.answer_registered_cell = lambda _owner, _doc, source_id, **_kw: reports.public(
        source_id, rows[source_id]["quote"],
    )
    monkeypatch.setattr(
        financial_ai_dialogue, "select_lookup_cell",
        lambda _settings, _question, _task, cells, _passages, **_kw: cells[0]["source_id"],
    )
    inputs = {}
    constraints = {"scope": "consolidated", "unit": "triệu đồng"}
    run = executor(reports)
    for name, day in (("current", "2025-12-31"), ("prior", "2024-12-31")):
        inputs[name] = await run(task(
            "TCB", task_id=name, metrics=["Tiền gửi NHNN"], constraints=constraints,
            time_scope={"kind": "date", "date": day},
        ), {})
    expression = task(
        "TCB", operation="calculate", metrics=["Tiền gửi NHNN"], constraints=constraints,
        time_scope={"kind": "unspecified"}, depends_on=["current", "prior"],
        parameters={"formula": "subtract", "operands": ["current", "prior"]},
    )
    result = await run(expression, inputs)
    assert result["status"] == "complete"
    assert result["calculation"]["value"] == "27809619"
    assert [item["source_id"] for item in result["calculation"]["operand_proofs"]] == [
        "current", "prior",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_available", [True, False])
async def test_undated_lookup_retrieves_context_and_keeps_verified_cell(worker_available):
    reports = Reports()
    entry = reports._exact.documents[reports.document["document_id"]]
    entry["duration_rows"] = []
    entry["rows"] = [
        {**cell("older", day="2025-01-01"), "duration_months": None, "quote": "600"},
        {**cell("latest"), "duration_months": None},
        {**cell("future", day="2026-06-30"), "duration_months": None, "quote": "900"},
    ]
    published, requested_sources = [], []

    def publish(owner, document_id, source_id, **options):
        published.append((document_id, source_id))
        return reports.public(source=source_id)

    def search(document_id, question):
        requested_sources.append((document_id, question))
        if not worker_available:
            raise ReportError(503, "FINANCIAL_REPORT_WORKER_UNAVAILABLE")
        return [{"source_id": "chunk", "quote": "A relevant passage.", "page": 5}]

    reports.answer_registered_cell = publish
    reports.lookup_passages = search
    request = task(time_scope={"kind": "latest_available"})
    service = FinancialTaskExecutor(
        reports, "owned", monotonic() + 3, as_of=date(2025, 12, 31),
    )

    result = await service(request, {})

    assert requested_sources == [
        ("report-AAA", "Báo cáo lưu chuyển tiền tệ riêng Cash movement AAA 30/06/2025"),
    ]
    assert published == [("report-AAA", "latest")]
    assert result["status"] == "complete"
    assert result["verified_numeric"]["value"] == "1200"
    assert result["verified_numeric"]["source_id"] == "latest"
    assert "30/06/2025" in result["answer"] and "kỳ gần nhất" in result["answer"]
    assert "999999" not in result["answer"]
    assert bool(result.get("_financial_lookup_context")) is worker_available
    assert result["financial"]["request_context"]["answer_path"] == "verified_cell_fallback"


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", ["AAA", "BBB", "CCC"])
async def test_binds_registered_issuer_and_passes_all_typed_constraints_without_router(ticker):
    reports = Reports(ticker)
    requested = task(ticker)
    result = await executor(reports)(requested, {})
    assert result["status"] == "complete"
    assert result["financial"]["revision"] == 2
    assert result["verified_numeric"]["value"] == "1200"
    assert f"Cash movement của {ticker} từ 01/01/2025 đến 30/06/2025 là 1.200 đồng." in (
        result["answer"]
    )
    assert "mã dòng 50, cột 3, trang PDF 5." in result["answer"]
    owner, document, question, previous, waiting = reports.calls[0]
    assert owner == "conversation:owned:hashed-capability"
    assert document == f"report-{ticker}" and previous is None
    assert ticker in question and "cash_flow" in question and "50" in question
    assert "01/01/2025" in question and "30/06/2025" in question
    assert "đồng" in question and "riêng" in question
    assert waiting[1].is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "constraints",
    [
        {"document_id": "report-OTHER", "scope": "separate"},
        {"document_id": "report-AAA", "scope": "consolidated"},
    ],
)
async def test_explicit_document_or_scope_mismatch_does_not_call_worker(constraints):
    reports = Reports()
    result = await executor(reports)(task(constraints=constraints), {})
    assert result["status"] == "source_limited"
    assert reports.calls == []


@pytest.mark.asyncio
async def test_future_period_is_preserved_and_not_substituted_with_existing_report():
    reports = Reports()
    requested = task(time_scope={"kind": "date", "date": "2035-12-31"})
    result = await executor(reports)(requested, {})
    assert result["status"] == "source_limited"
    assert result["task"]["time_scope"]["date"] == "2035-12-31"
    assert reports.calls == []


@pytest.mark.asyncio
async def test_two_equally_eligible_registered_reports_require_choice():
    reports = Reports()
    second = {**reports.document, "document_id": "report-second"}
    reports.documents.append(second)
    reports._exact.documents[second["document_id"]] = deepcopy(
        reports._exact.documents[reports.document["document_id"]]
    )
    result = await executor(reports)(task(), {})
    assert result["status"] == "clarify" and reports.calls == []


def test_explicit_quarter_disambiguates_the_report_independently_of_cell_date():
    reports = Reports()
    annual = reports.document
    annual["period"] = "Báo cáo riêng năm 2025"
    quarter = {**annual, "document_id": "report-q2", "period": "Báo cáo riêng quý 2 2025"}
    reports.documents.append(quarter)
    reports._exact.documents["report-q2"] = deepcopy(
        reports._exact.documents[annual["document_id"]]
    )
    requested = task(
        interpreted_question="BCTC riêng quý II/2025 AAA tại 30/06/2025",
        time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "separate"},
    )
    assert _bind_document(reports, requested) == (quarter, "")
    requested.constraints.document_id = annual["document_id"]
    assert _bind_document(reports, requested) == (None, "financial_source_constraints_unavailable")


def test_combined_report_without_exact_rows_can_be_searched_with_compatible_scope_and_period():
    reports = Reports("PTX", rows=[])
    reports.document.update(period="Báo cáo tổng hợp quý 3 2026", report_scope="combined",
                            period_end="2026-09-30")
    q = task("PTX", operation="narrative",
             interpreted_question="Theo BCTC tổng hợp quý III/2026 của PTX, cơ sở lập là gì?",
             time_scope={"kind": "date_range", "start": "2026-07-01", "end": "2026-09-30"},
             constraints={"scope": "combined"})
    assert _bind_document(reports, q) == (reports.document, "")
    for wrong_scope in ("consolidated", "separate"):
        q.constraints.scope = wrong_scope
        assert _bind_document(reports, q)[0] is None
    q.constraints.scope = "combined"
    q.operation = "lookup"
    assert _bind_document(reports, q) == (reports.document, "")
    q.time_scope = q.time_scope.model_copy(update={"end": date(2027, 9, 30)})
    assert _bind_document(reports, q)[0] is None


@pytest.mark.asyncio
async def test_missing_explicit_quarter_is_not_replaced_by_a_report_with_same_end_date():
    reports = Reports("TCB", rows=[])
    reports.document["period"] = "Báo cáo hợp nhất 6 tháng 2025"
    reports.lookup_evidence = lambda *_args: pytest.fail("Search must respect requested edition")
    entry = reports._exact.documents[reports.document["document_id"]]
    entry["rows"] = [
        cell(
            day="2025-06-30", label="Tổng tài sản", duration_months=None,
            scope="consolidated", statement="statement_of_financial_position",
        )
    ]
    result = await executor(reports)(task(
        "TCB", interpreted_question="Tổng tài sản trong BCTC hợp nhất quý II/2025 TCB",
        metrics=["Tổng tài sản"], time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "consolidated"},
    ), {})
    assert result["status"] == "source_limited"
    assert not result.get("verified_numeric") and not reports.calls


@pytest.mark.asyncio
async def test_scope_followup_reports_missing_standalone_without_reading_consolidated():
    reports = Reports("TCB", rows=[])
    reports.document["period"] = "Báo cáo hợp nhất quý II/2025"
    reports.lookup_evidence = lambda *_args: pytest.fail("Wrong report must not be searched")
    run = FinancialTaskExecutor(
        reports, "owned", monotonic() + 3,
        original_question="Vậy quay lại cuối tháng 6, nếu chỉ lấy bản riêng thì sao?",
    )
    result = await run(task(
        "TCB", interpreted_question="TCB phát hành giấy tờ có giá bao nhiêu tại 30/06/2025?",
        metrics=["Phát hành giấy tờ có giá"], time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "separate", "document_id": reports.document["document_id"]},
    ), {})

    assert result["financial_stop"] == "report_missing"
    assert result["answer"] == "Kho hiện chưa có BCTC riêng của TCB cho ngày 30/06/2025."
    assert not reports.calls


@pytest.mark.asyncio
async def test_original_reviewed_semiannual_requirement_survives_planner_binding():
    reports = Reports("TCB", rows=[])
    document = reports.document
    document["period"] = "Báo cáo hợp nhất Quý II/2025"
    entry = reports._exact.documents[document["document_id"]]
    entry["rows"] = [
        cell(
            day="2025-06-30", label="Tổng tài sản", duration_months=None,
            scope="consolidated", statement="statement_of_financial_position",
        )
    ]
    reports.lookup_evidence = lambda *_args: pytest.fail("Wrong report must not be searched")
    reports.answer_registered_cell = lambda *_args, **_kw: pytest.fail("Wrong report")
    run = FinancialTaskExecutor(
        reports, "owned", monotonic() + 3,
        original_question=(
            "Chỉ dùng báo cáo tài chính hợp nhất bán niên đã soát xét năm 2025 của TCB. "
            "Tổng tài sản tại 30/06/2025 là bao nhiêu?"
        ),
    )
    result = await run(task(
        "TCB", interpreted_question="Tổng tài sản tại 30/06/2025 là bao nhiêu?",
        metrics=["Tổng tài sản"], time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "consolidated", "document_id": document["document_id"]},
    ), {})

    assert result["status"] == "source_limited"
    assert result["warnings"] == ["financial_report_edition_unavailable"]
    assert not reports.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [429, 503, 504])
async def test_worker_outage_is_reported_without_retry_or_diagnostic_disclosure(code):
    reports = Reports()
    reports.error = ReportError(code, "FINANCIAL_REPORT_WORKER_BUSY")
    result = await executor(reports)(task(), {})
    assert result["status"] == "unavailable"
    assert len(reports.calls) == 1
    assert "Worker prose" not in result["answer"]


@pytest.mark.asyncio
async def test_timeout_marks_stop_event_and_does_not_launch_second_worker_call():
    reports = Reports()
    reports.wait_for_stop = True
    result = await executor(reports, 0.05)(task(), {})
    assert result["status"] == "unavailable"
    assert len(reports.calls) == 1
    assert reports.calls[0][4][1].is_set()


@pytest.mark.asyncio
async def test_cancellation_propagates_and_stops_later_worker_phases():
    reports = Reports()
    reports.wait_for_stop = True
    pending = asyncio.create_task(executor(reports)(task(), {}))
    async with asyncio.timeout(1):
        while not reports.entered.is_set():
            await asyncio.sleep(0.005)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert len(reports.calls) == 1 and reports.calls[0][4][1].is_set()


@pytest.mark.asyncio
async def test_shared_reports_are_serialized_across_two_executors():
    reports = Reports()
    reports.delay = 0.02
    results = await asyncio.gather(executor(reports)(task(), {}), executor(reports)(task(), {}))
    assert all(item["status"] == "complete" for item in results)
    assert reports.maximum_active == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_unit,expected", [("vnd", "1500"), ("million_vnd", "300001200")])
@pytest.mark.parametrize("prior_status", ["complete", "partial"])
async def test_derived_decimal_uses_signed_source_cells_and_unit_conversion_not_worker_prose(
    prior_unit, expected, prior_status
):
    reports = Reports(rows=[cell(), cell("cell-b", "2024-06-30", quote="(300)", unit=prior_unit)])
    reports.outputs = [reports.public(), reports.public("cell-b", "(300)")]
    run = executor(reports)
    left = task(task_id="left")
    right = task(
        task_id="right",
        time_scope={"kind": "date_range", "start": "2024-01-01", "end": "2024-06-30"},
    )
    dependencies = {"left": await run(left, {}), "right": await run(right, {})}
    dependencies["right"]["status"] = prior_status
    if prior_status == "partial":
        dependencies["right"]["financial"]["status"] = "partial"
        dependencies["right"]["answer"] = "Composition failed after finding the source cell."
    derived = task(
        task_id="difference",
        operation="calculate",
        time_scope={"kind": "unspecified"},
        parameters={"formula": "subtract", "operands": ["left", "right"]},
        depends_on=["left", "right"],
    )
    result = await run(derived, dependencies)
    assert result["status"] == "complete"
    assert result["calculation"]["value"] == expected
    assert result["calculation"]["unit"] == "vnd"
    assert len(reports.calls) == 2
    assert len(result["source_turns"]) == 2
    assert "999999" not in result["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("operand_status", ["review_required", "partial"])
async def test_unproved_duration_or_unit_calls_whole_calculation_once_and_requires_review(
    operand_status,
):
    reports = Reports(rows=[cell(unit="unknown"), cell("cell-b", "2024-06-30", quote="300")])
    reports.outputs = [
        reports.public(),
        reports.public("cell-b", "300"),
        reports.public(answer="Unproved worker subtraction draft"),
    ]
    run = executor(reports)
    left = task(task_id="left")
    right = task(
        task_id="right",
        time_scope={"kind": "date_range", "start": "2024-01-01", "end": "2024-06-30"},
    )
    dependencies = {"left": await run(left, {}), "right": await run(right, {})}
    dependencies["left"]["status"] = operand_status
    dependencies["left"]["verified_numeric"] = {"value": "999999", "unit": "vnd"}
    derived = task(
        task_id="difference",
        operation="calculate",
        time_scope={"kind": "unspecified"},
        parameters={"formula": "subtract", "operands": ["left", "right"]},
        depends_on=["left", "right"],
    )
    result = await run(derived, dependencies)
    assert result["status"] == "review_required"
    assert "calculation" not in result
    assert len(reports.calls) == 3
    question = reports.calls[-1][2]
    assert "01/01/2025" in question and "01/01/2024" in question
    assert "Giữ nguyên thứ tự" in question and "subtract" in question


@pytest.mark.asyncio
async def test_same_numeric_code_in_wrong_statement_cannot_certify_calculation_input():
    reports = Reports(
        rows=[cell(statement="income_statement", heading="Báo cáo kết quả hoạt động kinh doanh")]
    )
    result = await executor(reports)(task(), {})
    assert "verified_numeric" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unit,amount", [("đồng", "1.200 đồng"), ("triệu đồng", "0,0012 triệu đồng")]
)
async def test_typed_lookup_publishes_only_unique_pinned_cell_without_reparsing_question(
    unit, amount,
):
    reports = Reports()
    published = []

    def publish(owner, document, source_id):
        published.append((owner, document, source_id))
        return reports.public(source_id)

    reports.answer_registered_cell = publish
    requested = task()
    requested.constraints.unit = unit
    result = await executor(reports)(requested, {})
    assert result["status"] == "complete"
    assert result["verified_numeric"]["source_id"] == "cell-a"
    claim = f"Cash movement của AAA từ 01/01/2025 đến 30/06/2025 là {amount}."
    assert result["answer"] == (
        claim + "\nĐối chiếu trong Báo cáo lưu chuyển tiền tệ riêng, "
        "mã dòng 50, cột 3, trang PDF 5."
    )
    assert result["financial"]["citations"] == [
        {"source_id": "cell-a", "quote": "1.200", "claim_text": claim},
    ]
    assert reports.calls == []
    assert published[0][2] == "cell-a"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"label": "Different metric"},
        {"statement": "income_statement", "heading": "Báo cáo kết quả hoạt động kinh doanh"},
        {"day": "2025-03-31"},
    ],
)
async def test_typed_lookup_does_not_select_same_code_wrong_label_statement_or_period(change):
    reports = Reports(rows=[cell(**change)])

    def never_publish(*_args):
        pytest.fail("Different metric/statement/period is not a typed exact match")

    reports.answer_registered_cell = never_publish
    result = await executor(reports)(task(), {})
    assert "verified_numeric" not in result
    assert len(reports.calls) == 1


@pytest.mark.asyncio
async def test_duplicate_candidates_require_worker_adjudication_not_first_row_selection():
    reports = Reports(rows=[cell(), cell("other-source", quote="500")])
    reports.answer_registered_cell = lambda *_: pytest.fail("Ambiguous source must not publish")
    result = await executor(reports)(task(), {})
    # The explicit worker citation disambiguates the two candidates. It may
    # certify that cited cell after adjudication, never select the first row.
    assert result["verified_numeric"]["source_id"] == "cell-a"
    assert len(reports.calls) == 1


@pytest.mark.asyncio
async def test_comparative_period_missing_from_compact_index_can_search_report_but_is_not_proof():
    reports = Reports()
    comparative = task(
        time_scope={"kind": "date_range", "start": "2024-01-01", "end": "2024-06-30"}
    )
    result = await executor(reports)(comparative, {})
    assert len(reports.calls) == 1
    assert "01/01/2024" in reports.calls[0][2]
    assert "verified_numeric" not in result


@pytest.mark.asyncio
async def test_source_hash_drift_blocks_document_before_worker():
    reports = Reports()
    reports._exact.documents[reports.document["document_id"]]["sha256"] = "b" * 64
    result = await executor(reports)(task(), {})
    assert result["status"] == "source_limited" and reports.calls == []


@pytest.mark.asyncio
async def test_calculation_does_not_mix_scope_or_another_tasks_dependency_identity():
    reports = Reports()
    run = executor(reports)
    left = await run(task(task_id="left"), {})
    right = deepcopy(left)
    right["task"]["task_id"] = "right"
    right["task"]["constraints"]["scope"] = "consolidated"
    derived = task(
        task_id="difference",
        operation="calculate",
        time_scope={"kind": "unspecified"},
        parameters={"formula": "subtract", "operands": ["left", "right"]},
        depends_on=["left", "right"],
    )
    result = await run(derived, {"left": left, "right": right})
    assert result["status"] == "review_required"
    assert "financial_calculation_source_constraint_mismatch" in result["warnings"]
    right["task"]["task_id"] = "some-other-task"
    result = await run(derived, {"left": left, "right": right})
    assert result["status"] == "review_required"
    assert "financial_calculation_dependency_contract_invalid" in result["warnings"]
    assert len(reports.calls) == 1


def pinned_report(rows):
    reports = Reports(rows=rows)
    by_source = {row["source_id"]: row for row in rows}

    def publish(owner, document_id, source_id, **_options):
        assert owner and document_id == reports.document["document_id"]
        row = by_source[source_id]
        return reports.public(source_id, row["quote"])

    reports.answer_registered_cell = publish
    return reports


@pytest.mark.asyncio
@pytest.mark.parametrize(("caption", "extra_request", "expected"), [
    ("Tổng vay ngắn hạn và vay dài hạn", "", "complete"),
    ("Tổng nợ ngắn hạn và vay dài hạn", "", "review_required"),
    ("Tổng vay ngắn hạn và vay dài hạn", " và vốn chủ sở hữu", "review_required"),
])
async def test_two_verified_addends_with_a_generated_sum_caption(caption, extra_request, expected):
    labels = ["Vay ngắn hạn", "Vay dài hạn"]
    table = "statement_of_financial_position"
    report = pinned_report([
        cell(name, label=label, code=code, quote=quote, row=index, duration_months=None,
             statement=table, heading="Bảng cân đối kế toán riêng")
        for index, (name, label, code, quote) in enumerate(zip(
            ("left", "right"), labels, ("320", "338"), ("1.200", "2.000"), strict=True,
        ), start=5)
    ])
    period = {"kind": "date", "date": "2025-06-30"}
    question = (
        f"Cộng vay ngắn hạn và vay dài hạn{extra_request} tại 30/06/2025 thì được bao nhiêu đồng?"
        " Cho tôi xem hai số dùng để tính."
    )
    run = FinancialTaskExecutor(report, "owner", monotonic() + 3, original_question=question)
    lookups = {
        identity: await run(task(task_id=identity, metrics=[label], time_scope=period, constraints={}), {})
        for identity, label in zip(("left", "right"), labels, strict=True)
    }
    assert all("verified_numeric" in result for result in lookups.values())
    result = await run(task(
        operation="calculate", metrics=[caption], time_scope=period, constraints={},
        parameters={"formula": "add", "operands": ["left", "right"]},
        depends_on=["left", "right"],
    ), lookups)
    assert result["status"] == expected
    if expected == "complete":
        assert result["calculation"]["value"] == "3200"
        assert [proof["source_id"] for proof in result["calculation"]["operand_proofs"]] == ["left", "right"]
    else:
        assert "calculation" not in result


def grouped_add_fixture(labels, codes, quotes, *, metrics, comparison, question):
    table = "statement_of_financial_position"
    rows = [
        cell(source, label=label, code=code, quote=quote, row=row, duration_months=None,
             statement=table, heading="Bảng cân đối kế toán riêng")
        for source, label, code, quote, row in zip(
            ("first", "second"), labels, codes, quotes, (8, 9), strict=True,
        )
    ]
    reports = pinned_report(rows)
    reports.document.update(
        ticker="HPG", period="Báo cáo công ty mẹ 6 tháng 2025", period_end="2025-06-30",
    )
    entry = reports._exact.documents[reports.document["document_id"]]
    entry.update(rows=rows, duration_rows=[])
    context = {
        "time_scope": {"kind": "date", "date": "2025-06-30"},
        "constraints": {"scope": "separate", "document_id": reports.document["document_id"]},
    }
    if comparison == "difference":
        context["constraints"]["table"] = table
    lookup = task("HPG", task_id="group", metrics=labels, **context)
    addition = task(
        "HPG", task_id="addition", operation="calculate", metrics=metrics, depends_on=["group"],
        parameters={"formula": "add", "comparison": comparison, "operands": ["group"]}, **context,
    )
    run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=question)
    return reports, run, lookup, addition


@pytest.mark.asyncio
@pytest.mark.parametrize("group_references", [1, 2])
@pytest.mark.parametrize(
    ("labels", "codes", "quotes", "comparison", "question", "expected"),
    [
        (
            ["Vay ngắn hạn", "Vay dài hạn"], ["320", "338"],
            ["572.500.000.000", "4.350.000.000.000"], "none",
            "Theo BCTC riêng bán niên 2025 của HPG, cộng vay ngắn hạn và vay dài hạn tại "
            "30/06/2025 thì được bao nhiêu đồng? Cho tôi xem hai số dùng để tính.", "4922500000000",
        ),
        (
            ["Vay ngắn hạn", "Vay dài hạn"], ["320", "338"],
            ["572.500.000.000", "4.350.000.000.000"], "none",
            "Tổng của hai khoản vay ngắn hạn và vay dài hạn trên BCTC riêng bán niên HPG là "
            "bao nhiêu đồng? Nêu từng số rồi cộng.", "4922500000000",
        ),
        (
            ["Các khoản tương đương tiền", "Đầu tư nắm giữ đến ngày đáo hạn"], ["112", "123"],
            ["751.300.000.000", "228.767.090.411"], "difference",
            "Theo bảng cân đối kế toán riêng của HPG, tại 30/06/2025 cộng các khoản tương đương "
            "tiền (mã 112) với đầu tư nắm giữ đến ngày đáo hạn ngắn hạn (mã 123) được bao nhiêu "
            "đồng? Cho tôi xem hai số dùng để tính.", "980067090411",
        ),
        (
            ["Các khoản tương đương tiền", "Đầu tư nắm giữ đến ngày đáo hạn"], ["112", "123"],
            ["751.300.000.000", "228.767.090.411"], "difference",
            "Tính tổng dòng 112 (các khoản tương đương tiền) và dòng 123 (đầu tư nắm giữ đến ngày "
            "đáo hạn ngắn hạn). Ghi hai toán hạng và kết quả bằng đồng.", "980067090411",
        ),
    ],
)
async def test_grouped_dependency_addition_recertifies_two_named_amounts(
    labels, codes, quotes, comparison, question, expected, group_references,
):
    reports, run, lookup, addition = grouped_add_fixture(
        labels, codes, quotes, metrics=labels if comparison == "none" else [],
        comparison=comparison, question=question,
    )
    addition.parameters.operands = ["group"] * group_references
    group = await run(lookup, {})
    assert group["status"] == "complete"
    assert group["publication_validation"]["source_ids"] == ["first", "second"]
    result = await run(addition, {"group": group})
    assert result["status"] == "complete"
    assert result["calculation"]["value"] == expected
    assert result["calculation"]["unit"] == "vnd"
    assert result["calculation"]["operand_proofs"] == group["verified_numerics"]
    assert result["calculation"]["operand_order"] == ["group", "group"]
    assert result["source_turns"] == group["source_turns"]
    assert not reports.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    "missing source", "duplicate source", "duplicate address", "wrong citation", "wrong edition",
    "wrong day", "wrong row code", "absent metric", "third addend", "subtract", "too many references",
    "wrong requested code", "wrong requested date", "negation", "indirect negation",
    "amount condition", "later exclusion",
])
async def test_grouped_dependency_addition_rejects_unverified_or_unsupported_operands(invalid):
    labels = ["Vay ngắn hạn", "Vay dài hạn"]
    names = "vay ngắn hạn (mã 320) và vay dài hạn (mã 338)"
    if invalid == "third addend":
        names += " và nợ ngắn hạn"
    elif invalid == "wrong requested code":
        names = names.replace("338", "336")
    date = "31/12/2024" if invalid == "wrong requested date" else "30/06/2025"
    action = {"negation": "không tính tổng", "indirect negation": "tôi không yêu cầu cộng"}.get(invalid, "cộng")
    suffix = {
        "amount condition": " nếu chỉ tính khoản vay với ngân hàng?",
        "later exclusion": "? Đừng tính vay dài hạn trong kết quả.",
    }.get(invalid, "?")
    reports, run, lookup, addition = grouped_add_fixture(
        labels, ["320", "338"], ["1.200", "2.000"], metrics=labels, comparison="none",
        question=f"Theo BCTC riêng của HPG, {action} {names} tại {date} thì được bao nhiêu đồng{suffix}",
    )
    group = await run(lookup, {})
    assert group["status"] == "complete"
    proofs, sources = group["verified_numerics"], group["source_turns"]
    if invalid == "missing source":
        sources.pop()
    elif invalid == "duplicate source":
        proofs[1]["source_id"] = "first"
        group["publication_validation"]["source_ids"][1] = "first"
    elif invalid == "duplicate address":
        proofs[1]["row"] = proofs[0]["row"]
    elif invalid == "wrong citation":
        sources[1]["citations"][0]["quote"] = "99.999"
    elif invalid == "wrong edition":
        proofs[1]["document_sha256"] = "b" * 64
    elif invalid == "wrong day":
        proofs[1]["day"] = "2024-12-31"
    elif invalid == "wrong row code":
        proofs[1]["row_code"] = "339"
    elif invalid == "absent metric":
        addition.metrics[1] = "Nợ ngắn hạn"
    elif invalid == "subtract":
        addition.parameters.formula = "subtract"
    elif invalid == "too many references":
        addition.parameters.operands.extend(["group", "group"])
    result = await run(addition, {"group": group})
    assert result["status"] == "review_required"
    assert "calculation" not in result
    assert not reports.calls


@pytest.mark.asyncio
async def test_cash_flow_interest_gap_compares_payment_magnitude_but_preserves_printed_sign():
    cost, paid = "Chi phí lãi vay", "Tiền lãi vay đã trả"
    question = (
        "Trong báo cáo lưu chuyển tiền tệ riêng của AAA nửa đầu 2025, chi phí lãi vay ở phần "
        "điều chỉnh và tiền lãi vay đã trả chênh nhau bao nhiêu? Vì sao hai dòng này có thể khác nhau?"
    )
    reports = pinned_report([
        cell("expense", label=cost, code="06", quote="62.018.158.906"),
        cell("payment", label=paid, code="14", row=10, quote="(44.072.180.824)"),
    ])
    reports.document.update(period="Báo cáo công ty mẹ 6 tháng 2025", period_end="2025-06-30")
    plan = bind_explicit_accounting_question(question, {"documents": [{
        "id": reports.document["document_id"], "ticker": "AAA", "scope": "separate",
        "title": "AAA · Báo cáo công ty mẹ 6 tháng 2025", "edition_end": "2025-06-30",
        "report_period": {"start": "2025-01-01", "end": "2025-06-30"},
    }]})
    [planned] = plan.tasks
    result = await FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=question)(planned, {})
    assert result["status"] == "complete"
    assert result["calculation"]["value"] == "17945978082"
    assert result["calculation"]["operand_proofs"][1]["value"] == "-44072180824"
    assert "thời điểm ghi nhận chi phí và thời điểm thanh toán" in result["answer"]
    signed = question.replace("chênh nhau bao nhiêu", "trừ số in có dấu thì bằng bao nhiêu")
    signed_result = await FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=signed)(planned, {})
    assert signed_result["calculation"]["value"] == "106090339730"
    assert "comparison_basis" not in signed_result["calculation"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("second_label", "second_code", "expected"), [
    ("Đầu tư nắm giữ đến ngày đáo hạn ngắn hạn", "123", "complete"),
    ("Đầu tư nắm giữ đến ngày đáo hạn dài hạn", "123", "partial"),
    ("Đầu tư nắm giữ đến ngày đáo hạn ngắn hạn", "125", "partial"),
])
async def test_expression_verifies_balance_sheet_row_code_and_term(second_label, second_code, expected):
    table = "statement_of_financial_position"
    rows = [
        cell(source, label=label, code=code, quote=quote, row=row, duration_months=None,
             statement=table, heading="Bảng cân đối kế toán riêng")
        for source, label, code, quote, row in [
            ("cash", "Các khoản tương đương tiền", "112", "1.200", 5),
            ("investment", "Đầu tư nắm giữ đến ngày đáo hạn", "123", "2.000", 6),
        ]
    ]
    report = pinned_report(rows)
    period = {"kind": "date", "date": "2025-06-30"}
    request = task(operation="calculate", time_scope=period, constraints={"table": table}, expression={
        "inputs": [
            {"id": "left", "metric": rows[0]["label"], "row_code": "112", "time_scope": period},
            {"id": "right", "metric": second_label, "row_code": second_code, "time_scope": period},
        ],
        "steps": [{"id": "total", "op": "add", "args": ["left", "right"]}],
        "result": "total", "result_unit": "vnd",
    })
    result = await executor(report)(request, {})
    assert result["status"] == expected
    if expected == "complete":
        assert result["calculation"]["value"] == "3200"
        assert result["publication_validation"]["source_ids"] == ["cash", "investment"]
    else:
        assert "calculation" not in result


@pytest.mark.asyncio
async def test_dynamic_expression_binds_every_named_cell_and_rejects_a_source_substitution():
    rows = [
        cell("primary", period_start="2025-01-01", quote="1.200"),
        cell("prior", day="2024-06-30", period_start="2024-01-01", quote="1.000", col=4),
    ]
    reports = pinned_report(rows)
    inputs = [
        {"id": key, "source_id": row["source_id"], "metric": row["label"],
         "time_scope": {"kind": "date_range", "start": row["period_start"], "end": row["day"]}}
        for key, row in zip(("first", "second"), rows, strict=True)
    ]
    request = task(operation="calculate", constraints={}, expression={
        "inputs": inputs, "steps": [{"id": "growth", "op": "percent_change", "args": ["first", "second"]}],
        "result": "growth", "result_unit": "percent",
    })
    result = await executor(reports)(request, {})
    assert result["status"] == "complete"
    assert result["calculation"]["value"] == "20.0"
    assert result["publication_validation"]["source_ids"] == ["primary", "prior"]
    assert reports._exact.pdf_reads == 2

    publish = reports.answer_registered_cell

    def wrong_source(owner, document_id, source_id, **options):
        return publish(owner, document_id, "primary", **options)

    reports.answer_registered_cell = wrong_source
    result = await executor(reports)(request, {})
    assert result["status"] == "partial"
    assert "calculation" not in result
    assert result["warnings"] == ["financial_expression_inputs_unverified"]
    assert not reports.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("formula", [
    "compare_absolute_changes", "percent_of_total_change", "magnitude_share_change",
])
async def test_grouped_financial_calculation_reuses_four_verified_cells(formula):
    days = ("2025-06-30", "2024-12-31")
    rows = [
        cell(source, day, label=label, quote=value, duration_months=None, row=row, col=col)
        for label, row, sources, values in (
            ("First amount", 8, ("a_c", "a_p"), ("(10)", "(20)")),
            ("Second amount", 9, ("b_c", "b_p"), ("200", "200")),
        )
        for source, day, value, col in zip(sources, days, values, (3, 4), strict=True)
    ]
    reports = pinned_report(rows)
    labels = ["First amount", "Second amount"]
    request = task(
        operation="calculate", metrics=labels, constraints={},
        time_scope={"kind": "comparison", "intervals": [{"date": day} for day in days]},
        parameters={"formula": formula, "operands": labels},
    )
    result = await executor(reports)(request, {})
    assert result["status"] == "complete"
    assert result["publication_validation"]["source_ids"] == ["a_c", "a_p", "b_c", "b_p"]
    assert [p["value"] for p in result["verified_numerics"]] == ["-10", "-20", "200", "200"]
    if formula == "compare_absolute_changes":
        assert result["calculation"]["changes"] == ["10", "0"]
        assert "First amount biến động nhiều hơn" in result["answer"]
    else:
        assert result["calculation"]["unit"] == "percentage_point"
        assert result["calculation"]["value"] == ("5" if formula == "percent_of_total_change" else "-5")
        assert "5,0000 điểm phần trăm" in result["answer"]
    assert len(result["source_turns"]) == 4 and not reports.calls


@pytest.mark.asyncio
async def test_acronym_in_question_and_plan_refines_to_the_registered_specific_row():
    rows = [
        cell("total", label="Tài sản tài chính", quote="9.000", row=9),
        cell("specific", label="Các tài sản tài chính ghi nhận thông qua lãi/lỗ (FVTPL)", row=10),
    ]
    reports = pinned_report(rows)
    request = task(
        metrics=["Tài sản tài chính"], constraints={},
        financial_search_query="Các tài sản tài chính ghi nhận thông qua lãi/lỗ FVTPL",
    )
    questions = [
        ("Tài sản tài chính loại fvtpl là bao nhiêu?", "specific"),
        ("Tài sản tài chính là bao nhiêu?", "total"),
    ]
    for question, expected in questions:
        run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=question)
        result = await run(request, {})
        assert result["verified_numeric"]["source_id"] == expected
    assert not reports.calls


@pytest.mark.parametrize(
    ("comparison", "formula", "unit", "order", "expected"),
    [
        ("difference", "subtract", None, ["2025-06-30", "2024-06-30"], ["1200", "1000"]),
        ("percent_change", "percent_change", "%", ["2025-06-30", "2024-06-30"], ["1200", "1000"]),
        ("ratio", "ratio", "lần", ["2024-06-30", "2025-06-30"], ["1000", "1200"]),
    ],
)
@pytest.mark.asyncio
async def test_typed_compare_uses_ordered_input_cells_with_redundant_formula(
    comparison, formula, unit, order, expected,
):
    reports = pinned_report([cell(), cell("prior", day="2024-06-30", quote="1.000", col=4)])
    requested = task(
        operation="compare",
        time_scope={"kind": "comparison", "intervals": [
            {"start": "2025-01-01", "end": "2025-06-30"},
            {"start": "2024-01-01", "end": "2024-06-30"},
        ]},
        parameters={"comparison": comparison, "formula": formula, "operands": order},
        constraints={"document_id": reports.document["document_id"], "unit": unit},
    )
    result = await executor(reports)(requested, {})
    assert result["status"] == "complete"
    assert [proof["value"] for proof in result["verified_numerics"]] == expected
    assert not reports.calls


@pytest.mark.parametrize(
    "step", ["metric", "period", "default_period", "already_chosen", "explicit_metric_period"],
)
@pytest.mark.asyncio
async def test_archived_comparison_resumes_verified_periods_and_preserves_metric_choice(step):
    label = "Doanh thu hoạt động tài chính"
    document = "report-AAA"
    turn_id = "same-owned-turn"
    refs = {
        "statement": "income_statement", "table_id": "page-9", "label": label, "code": "21",
        "heading": "Báo cáo kết quả hoạt động kinh doanh",
    }
    reports = pinned_report([
        cell("income-current", quote="1.200", **refs),
        cell("income-prior", day="2024-06-30", quote="1.000", col=4, **refs),
        cell("cash-current", label="Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia"),
        cell("cash-prior", day="2024-06-30", label="Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia"),
    ])
    explicit_metric = step == "explicit_metric_period"
    requested = task(
        operation="compare", metrics=["financial_income" if explicit_metric else "revenue"],
        time_scope={"kind": "comparison", "intervals": [
            {"start": "2025-01-01", "end": "2025-06-30"},
            {"start": "2024-01-01", "end": "2024-06-30"},
        ]},
        parameters={
            "comparison": "percent_change", "formula": "percent_change",
            "operands": ["2025-06-30", "2024-06-30"],
        },
        constraints={"document_id": document, "scope": "separate", "unit": "%"},
    )
    plan = QueryPlan(
        original_question="doanh thu so với cùng kì năm trước như thế nào",
        action="execute", tasks=[requested],
    )
    metric_source = {
        "status": "clarify", "turn_id": turn_id, "document_id": document, "revision": 1,
        "answer": "Bạn muốn xem chỉ tiêu nào? Các mục dưới đây có ý nghĩa khác nhau.",
        "options": [{"id": "metric-2", "label": label}],
    }
    period_source = {
        **metric_source, "revision": 2,
        "answer": "Bạn muốn xem kỳ hoặc ngày nào? Mốc này cần được xác nhận.",
        "options": [{"id": "primary-period", "label": "6 tháng đầu năm 2025"}],
    }
    duplicate_source = {
        **period_source, "revision": 3, "options": [],
        "answer": "Mình đang hỏi lại một phần đã được bạn chọn.",
    }
    source = {"metric": metric_source, "already_chosen": duplicate_source}.get(step, period_source)
    section = {"task_id": requested.task_id, "financial": source, "status": "clarify"}
    unrelated = {"task_id": "other", "status": "complete", "answer": "Tin tức đã hoàn tất."}
    saved = {"query_plan": plan.model_dump(mode="json"), "sections": [section, unrelated]}
    metric_click = {"turn_id": turn_id, "revision": 1, "option_id": "metric-2"}
    period_click = {"turn_id": turn_id, "revision": 2, "option_id": "primary-period"}
    archived = [
        SimpleNamespace(
            response={"sections": [{"financial": period_source}]}, question=label,
            request_context={"resolved_options": {"financial_followup": metric_click}},
        ),
        SimpleNamespace(response={"sections": [{"financial": metric_source}]}, request_context={}),
    ]
    if step == "already_chosen":
        archived.insert(0, SimpleNamespace(
            response={"sections": [{"financial": duplicate_source}]},
            question="6 tháng đầu năm 2025",
            request_context={"resolved_options": {"financial_followup": period_click}},
        ))
    db = SimpleNamespace(scalars=lambda _query: SimpleNamespace(
        all=lambda: [] if explicit_metric else archived,
    ))
    followup = {
        "metric": metric_click,
        "period": period_click,
        "default_period": {"turn_id": turn_id, "revision": 2},
        "already_chosen": {"turn_id": turn_id, "revision": 3},
        "explicit_metric_period": period_click,
    }[step]
    request = QueryRequest(
        question="nào cũng được" if step.endswith("period") or step == "already_chosen"
        else "Không dùng nội dung ô nhập",
        options={"financial_followup": followup},
    )
    result = await _resume_verified_financial_comparison(
        request, db, reports, "owner", saved, section, source,
        FinancialFollowup.model_validate(followup), now=datetime(2026, 11, 18, tzinfo=UTC),
    )
    assert result.status == "success"
    assert result.sections[1] == unrelated
    assert result.query_plan["tasks"][0]["metrics"] == [
        "financial_income" if explicit_metric else label,
    ]
    assert [proof["source_id"] for proof in result.sections[0]["verified_numerics"]] == [
        "income-current", "income-prior",
    ]
    assert not reports.calls


@pytest.mark.parametrize("mode", ["repeat", "changed_period", "wrong_row"])
def test_unresolved_legacy_worker_comparison_cannot_repeat_period_or_publish_draft(mode):
    period = "6 tháng đầu năm 2025"
    question = "Bạn muốn xem kỳ hoặc ngày nào?"
    current = {
        "status": "clarify", "answer": question, "options": [{"id": "period-1", "label": period}],
    }
    next_answer = {
        "status": "clarify", "answer": question, "options": [{
            "id": "period-2",
            "label": "Bán niên 2025" if mode == "repeat" else "Quý II/2025",
        }],
    }
    if mode == "wrong_row":
        next_answer = {
            "status": "draft", "answer": "Doanh thu đạt 9.999 đồng.",
            "citations": [{"page": 10, "source_id": "wrong-cash-flow", "quote": "9.999"}],
        }
    response = QueryResponse(
        trace_id="trace", status="success" if mode == "wrong_row" else "partial",
        answer=next_answer["answer"], financial=next_answer, dataset_snapshot_id="financial_report",
        warnings=[], claims=[],
    )
    followup = FinancialFollowup(turn_id="owned-turn", revision=1, option_id="period-1")
    section = {"task_id": "a"}
    saved = {"query_plan": {"tasks": [{"task_id": "a", "operation": "compare"}]}}
    _guard_worker_clarification(response, saved, section, current, followup, period)
    if mode == "repeat":
        assert response.financial["status"] == "review_required"
        assert period in response.answer and response.financial["options"] == []
    elif mode == "changed_period":
        assert response.financial["status"] == "clarify"
        assert response.financial["options"] == next_answer["options"]
    else:
        assert response.financial["status"] == "review_required" and response.status == "partial"
        assert "9.999" not in response.answer and response.financial["citations"] == []
        assert response.financial["candidate_sources"][0]["source_id"] == "wrong-cash-flow"


@pytest.mark.asyncio
async def test_cash_shorthand_keeps_both_report_scopes_before_calculating_difference():
    balance = "statement_of_financial_position"
    label = "Tiền và các khoản tương đương tiền"
    rows = [
        cell("parent-cash", label=label, duration_months=None, statement=balance, code="110", quote="1.200"),
        cell("parent-cash-only", label="Tiền", duration_months=None, statement=balance, code="111"),
        cell("group-cash", label=label, duration_months=None, statement=balance, code="110",
             quote="3.400", scope="consolidated"),
    ]
    reports = Reports(rows=rows[:2])
    group = {**reports.document, "document_id": "group-aaa", "sha256": "b" * 64}
    reports.documents.append(group)
    reports._exact.documents[group["document_id"]] = {"sha256": group["sha256"], "rows": rows[2:]}

    def publish(owner, document_id, source_id, **kwargs):
        registered = reports._exact.documents[document_id]
        row, = [item for key in ("rows", "duration_rows") for item in registered.get(key, [])
                if item["source_id"] == source_id]
        return reports.public(source_id, row["quote"], document_id=document_id)

    reports.answer_registered_cell = publish
    date_scope = {"kind": "date", "date": "2025-06-30"}
    run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=(
        "Cuối tháng 6/2025, AAA có bao nhiêu tiền và tương đương tiền nếu tính cả nhóm? "
        "Nếu chỉ nhìn công ty mẹ thì hai số lệch nhau bao nhiêu?"
    ))
    dependencies = {}
    for doc, scope in ((group, "consolidated"), (reports.document, "separate")):
        dependency = task(task_id=scope, interpreted_question="Tiền và tương đương tiền của AAA",
                          metrics=["Tiền và tương đương tiền"], time_scope=date_scope,
                          constraints={"scope": scope, "document_id": doc["document_id"]})
        dependencies[scope] = await run(dependency, {})
    result = await run(task(
        operation="calculate", metrics=[], constraints={}, time_scope=date_scope,
        parameters={"formula": "subtract", "comparison": "difference", "operands": list(dependencies)},
        depends_on=list(dependencies),
    ), dependencies)

    assert result["status"] == "complete" and result["calculation"]["value"] == "2200"
    assert [proof["source_id"] for proof in result["calculation"]["operand_proofs"]] == [
        "group-cash", "parent-cash",
    ]
    assert reports.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("cash_first", [True, False])
async def test_cash_shortfall_answers_the_question_in_either_operand_order(cash_first):
    balance = "statement_of_financial_position"
    cash, debt = "Tiền và tương đương tiền", "Nợ ngắn hạn"
    reports = pinned_report([
        cell("cash", label="Tiền và các khoản tương đương tiền", duration_months=None,
             statement=balance, code="110", quote="200"),
        cell("debt", label="Nợ phải trả ngắn hạn", duration_months=None,
             statement=balance, code="310", quote="800"),
    ])
    question = ("Nếu AAA chỉ lấy tiền và tương đương tiền để trả hết nợ ngắn hạn thì có đủ không? "
                "Thiếu bao nhiêu?")
    run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=question)
    result = await run(task(
        interpreted_question=question, operation="calculate", metrics=[cash, debt],
        time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "separate", "table": balance},
        parameters={"formula": "subtract", "operands": [cash, debt] if cash_first else [debt, cash]},
    ), {})
    assert result["status"] == "complete" and "Còn thiếu 600 đồng." in result["answer"]
    assert result["calculation"]["value"] == ("-600" if cash_first else "600")
    assert reports.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("dependencies", [False, True])
async def test_sum_minus_calculates_three_verified_cells_in_order(dependencies):
    balance = "statement_of_financial_position"
    labels = ["fvtpl_financial_assets", "Tiền và các khoản tương đương tiền", "Nợ ngắn hạn"]
    ids = ["assets", "cash", "debt"]
    reports = pinned_report([
        cell(ids[0], label="Các tài sản tài chính ghi nhận thông qua lãi/lỗ (FVTPL)",
             duration_months=None, statement=balance, code="112", quote="900"),
        cell(ids[1], label=labels[1], duration_months=None, statement=balance, code="111", quote="200"),
        cell(ids[2], label="Nợ phải trả ngắn hạn", duration_months=None,
             statement=balance, code="310", quote="800", page=8),
    ])
    time_scope = {"kind": "date", "date": "2025-06-30"}
    constraints = {"scope": "separate", "table": balance}
    question = "Giả sử bán tài sản FVTPL rồi cộng với tiền và trả hết nợ ngắn hạn, dư hay thiếu bao nhiêu?"
    run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=question)
    inputs = {}
    if dependencies:
        for identity, label in zip(ids, labels, strict=True):
            lookup = task(task_id=identity, metrics=[label], time_scope=time_scope, constraints=constraints)
            inputs[identity] = await run(lookup, {})
    result = await run(task(
        operation="calculate", metrics=labels, time_scope=time_scope, constraints=constraints,
        depends_on=list(inputs), parameters={"formula": "sum_minus", "comparison": "difference",
                                           "operands": ids if dependencies else labels},
    ), inputs)

    assert result["status"] == "complete"
    assert result["calculation"]["formula"] == "sum_minus"
    assert result["calculation"]["value"] == "300"
    assert [proof["source_id"] for proof in result["calculation"]["operand_proofs"]] == ids
    assert [source["citations"][0]["source_id"] for source in result["source_turns"]] == ids
    assert "Theo giả định đã nêu, tổng hai khoản đầu là 1.100 đồng." in result["answer"]
    assert "còn dư 300 đồng" in result["answer"]
    assert reports.calls == []


@pytest.mark.parametrize(("field", "altered"), [
    ("day", "2024-12-31"), ("scope", "combined"), ("source_id", "cash"),
    ("document_id", "other-report"), ("period_start", "2025-01-01"), ("unit", None),
])
def test_sum_minus_cannot_mix_or_duplicate_source_cells(field, altered):
    order = ["assets", "cash", "debt"]
    calculation = task(operation="calculate", metrics=order,
                       time_scope={"kind": "date", "date": "2025-06-30"},
                       parameters={"formula": "sum_minus", "operands": order})
    proofs = [
        {"value": "20", "unit": "vnd", "ticker": "AAA", "source_id": identity,
         "document_id": "report", "document_sha256": "a" * 64, "scope": "separate",
         "period_start": None, "day": "2025-06-30"}
        for identity in order
    ]
    proofs[-1][field] = altered

    assert FinancialTaskExecutor._arithmetic(calculation, proofs) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("equity, matches", [("900.000.000", True), ("899.999.999", False)])
async def test_bound_subtraction_checks_third_verified_cell_across_pages_and_units(equity, matches):
    statement = "statement_of_financial_position"
    rows = [
        cell("assets", duration_months=None, statement=statement, label="Tổng cộng tài sản",
             code="270", page=7, quote="1.500", unit="million_vnd"),
        cell("debt", duration_months=None, statement=statement, label="Nợ phải trả",
             code="300", page=8, quote="600.000.000"),
        cell("equity", duration_months=None, statement=statement, label="Vốn chủ sở hữu",
             code="400", page=8, quote=equity),
        cell("equity-detail", duration_months=None, statement=statement, label="Vốn chủ sở hữu",
             code="410", page=8, quote=equity),
    ]
    reports = pinned_report(rows)
    order = ["tổng tài sản", "nợ phải trả", "vốn chủ sở hữu"]
    calculation = task(
        operation="calculate", metrics=order,
        time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "separate", "table": statement, "unit": "đồng"},
        parameters={"formula": "subtract", "comparison": "equals", "operands": order},
    )

    result = await executor(reports)(calculation, {})

    assert result["status"] == "complete"
    assert result["calculation"]["value"] == "900000000"
    assert result["calculation"]["comparison"]["matches"] is matches
    assert [p["page"] for p in result["calculation"]["operand_proofs"]] == [7, 8, 8]
    assert [r["citations"][0]["source_id"] for r in result["source_turns"]] == [
        "assets", "debt", "equity",
    ]
    assert "900.000.000 đồng" in result["answer"]
    assert ("bằng với" if matches else "khác với") in result["answer"]
    assert reports.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("full_range", [False, True])
async def test_bound_two_period_subtraction_uses_explicit_order_without_dependencies(full_range):
    reports = pinned_report([cell(), cell("prior", "2024-06-30", quote="(300)")])
    time_scope = {
        "kind": "comparison", "intervals": [
            {"start": "2025-01-01", "end": "2025-06-30"},
            {"start": "2024-01-01", "end": "2024-06-30"},
        ],
    }
    days = ["2024-06-30", "2025-06-30"]
    order = [f"{day[:4]}-01-01..{day}" for day in days] if full_range else days
    run = executor(reports)
    result = await run(task(
        operation="calculate", time_scope=time_scope,
        parameters={"formula": "subtract", "operands": order},
    ), {})

    assert result["status"] == "complete"
    assert result["calculation"]["value"] == "-1500"
    assert [p["day"] for p in result["calculation"]["operand_proofs"]] == days
    assert reports.calls == []

    result = await run(task(
        operation="calculate", time_scope=time_scope,
        parameters={"formula": "subtract", "operands": ["2024-12-31", "2025-06-30"]},
    ), {})
    assert result["status"] == "review_required" and "calculation" not in result
    assert reports.calls == []

    result = await run(task(
        operation="calculate", time_scope=time_scope,
        parameters={"formula": "subtract", "operands": ["2025-06-30", "2025-01-01..2025-06-30"]},
    ), {})
    assert result["status"] == "review_required" and "calculation" not in result
    assert reports.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("formula", "values", "expected", "unit"), [
    ("add", ("1.200", "(300)", "600"), "1500", "vnd"),
    ("mean", ("1.200", "(300)", "600"), "500", "vnd"),
    ("mean", ("1.200", "(300)", "600", "100"), "400", "vnd"),
    ("ratio", ("1.200", "300"), "4", "ratio"),
    ("percent_of_total", ("300", "1.200"), "25.00", "percent"),
    ("percent_change", ("300", "1.200"), "-75.00", "percent"),
    ("percent_change", ("(300)", "(200)"), "50.0", "percent"),
    ("loss_margin", ("(300)", "1.200"), "25.00", "percent"),
])
async def test_calculation_reads_each_verified_source_cell(formula, values, expected, unit):
    metrics = [f"Chỉ tiêu {index}" for index in range(len(values))]
    reports = pinned_report([
        cell(f"cell-{index}", quote=quote, label=metrics[index], row=index + 1)
        for index, quote in enumerate(values)
    ])
    result = await executor(reports)(task(
        operation="calculate", metrics=metrics,
        parameters={"formula": formula, "operands": metrics},
        constraints={
            "scope": "separate", "table": "cash_flow",
            "unit": {"percent": "%", "ratio": "lần"}.get(unit),
        },
    ), {})
    assert result["status"] == "complete"
    calculation = result["calculation"]
    assert calculation["value"] == expected and calculation["unit"] == unit
    assert [proof["quote"] for proof in calculation["operand_proofs"]] == list(values)
    assert len(result["source_turns"]) == len(values)
    assert reports.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("baseline, expected_rate", [("1.000", "20.0"), ("0", None)])
async def test_percentage_and_money_change_both_use_the_verified_period_values(baseline, expected_rate):
    reports = pinned_report([cell(), cell("prior", day="2024-06-30", quote=baseline, col=4)])
    question = "Mức thay đổi so với cùng kỳ bao nhiêu, tính cả số tiền lẫn tỷ lệ?"
    run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=question)
    result = await run(task(
        operation="calculate",
        time_scope={"kind": "comparison", "intervals": [
            {"start": "2025-01-01", "end": "2025-06-30"},
            {"start": "2024-01-01", "end": "2024-06-30"},
        ]},
        parameters={"comparison": "difference", "formula": "percent_change",
                    "operands": ["2025-06-30", "2024-06-30"]},
        constraints={"document_id": reports.document["document_id"], "unit": "%"},
    ), {})
    assert result["status"] == "complete"
    assert len(result["source_turns"]) == 2
    if expected_rate is None:
        assert "1.200 đồng" in result["answer"] and "tỷ lệ không xác định" in result["answer"]
    else:
        assert result["calculation"]["absolute_change"] == {"unit": "vnd", "value": "200"}
        assert "Chênh lệch là 200 đồng" in result["answer"] and "20%" in result["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("question", "factor", "expected"), [
    ("Lấy số gốc nhân với 10%.", "0.1", "120.0"),
    ("10% của số gốc là bao nhiêu?", "0.1", "120.0"),
    ("Lấy số gốc nhân 1,5 lần.", "1.5", "1800.0"),
    ("Lấy số gốc × -2.", "-2", "-2400"),
    ("Lấy số gốc nhân với 0.", "0", "0"),
    ("Lấy số gốc nhân với 2.", "3", None),
    ("Lấy số gốc nhân với 2 triệu đồng.", "2", None),
    ("Tính xem số tiền sẽ là bao nhiêu?", "2", None),
])
async def test_multiplication_revalidates_user_factor(question, factor, expected):
    reports = pinned_report([cell()])
    run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=question)
    result = await run(task(
        operation="calculate", parameters={
            "formula": "multiply", "factor": factor, "operands": ["Cash movement"],
        },
    ), {})
    if expected is None:
        assert result["warnings"] == ["financial_calculation_factor_unverified"]
        assert "calculation" not in result
    else:
        calculation = result["calculation"]
        assert calculation["value"] == expected and calculation["factor"] == factor
        assert len(result["source_turns"]) == 1
        assert calculation["unit"] == "vnd"
    assert reports.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("formula", ["ratio", "percent_change", "percent_of_total", "loss_margin"])
async def test_zero_denominator_keeps_both_sources_and_explains_undefined_result(formula):
    reports = pinned_report([cell(quote="(300)"), cell("zero-base", label="Base", quote="0")])
    result = await executor(reports)(task(
        operation="calculate", metrics=["Cash movement", "Base"],
        parameters={"formula": formula, "operands": ["Cash movement", "Base"]},
    ), {})
    assert result["status"] == "complete" and len(result["source_turns"]) == 2
    assert "mẫu số bằng 0" in result["answer"] and "calculation" not in result
    assert [proof["value"] for proof in result["verified_numerics"]] == ["-300", "0"]
    assert reports.calls == []


@pytest.mark.asyncio
async def test_calculation_with_future_date_reports_missing_edition_without_substituting():
    reports = pinned_report([cell()])
    reports.document["period_end"] = "2025-06-30"
    result = await executor(reports)(task(
        operation="calculate", metrics=["Cash movement", "Assets"],
        time_scope={"kind": "date", "date": "2035-06-30"},
        parameters={"formula": "percent_of_total", "operands": ["Cash movement", "Assets"]},
    ), {})
    assert result["financial_stop"] == "report_missing" and "30/06/2035" in result["answer"]
    assert "calculation" not in result and reports.calls == []


@pytest.mark.asyncio
async def test_note_calculation_recovers_literal_line_when_plan_broadens_metric():
    original = "Theo mục V.24, phí lãi vay ngân hàng lũy kế sáu tháng 2025 tăng bao nhiêu so với 2024?"
    source = {
        "label": "Phí lãi vay NH", "section_ref": "V.24", "section_source_id": "note-heading",
        "code": None, "statement": "notes", "source_kind": "registered_source_cell",
    }
    current = cell("current", quote="1.500", period_start="2025-01-01", **source)
    prior = cell("prior", "2024-06-30", quote="1.200", period_start="2024-01-01", col=4, **source)
    wrong_table = {**current, "source_id": "cash-flow", "section_ref": None, "label": "Chi phí lãi vay"}
    reports = pinned_report([current, prior, wrong_table])
    run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=original)
    constraints = {"scope": "separate", "table": "notes", "section_ref": "V.24"}
    inputs = {}
    for identity, year in (("current", 2025), ("prior", 2024)):
        inputs[identity] = await run(task(
            task_id=identity, metrics=["Chi phí lãi vay"], constraints=constraints,
            interpreted_question=f"Phí lãi vay ngân hàng sáu tháng {year}",
            financial_search_query="phí lãi vay ngân hàng",
            time_scope={"kind": "calendar_period", "unit": "months", "expression": f"6 tháng {year}",
                        "start": f"{year}-01-01", "end": f"{year}-06-30"},
        ), {})
    result = await run(task(
        operation="calculate", depends_on=["current", "prior"], metrics=["Chi phí lãi vay"],
        constraints=constraints, time_scope={"kind": "unspecified"},
        parameters={"formula": "subtract", "comparison": "difference", "operands": ["current", "prior"]},
    ), inputs)

    assert result["status"] == "complete"
    assert result["calculation"]["value"] == "300"
    assert [proof["source_id"] for proof in result["calculation"]["operand_proofs"]] == ["current", "prior"]
    assert reports.calls == []


@pytest.mark.asyncio
async def test_dependent_margin_preserves_both_explicit_qualified_statement_lines():
    profit = "Lợi nhuận gộp về cung cấp dịch vụ"
    revenue = "Doanh thu thuần về cung cấp dịch vụ"
    original = f"Sáu tháng đầu 2025, {profit} bằng bao nhiêu phần trăm {revenue}?"
    statement = "income_statement"
    table = {"statement": statement, "table_id": "income-table", "page": 9,
             "period_start": "2025-01-01"}
    rows = [
        cell("gross-profit", label="Lợi nhuận gộp", code="20", row=8,
             quote="100.000.000.000", **table),
        cell("services-profit", label=f"{profit}<br>(20=10-11)", code="20", row=10,
             quote="51.136.046.880", **table),
        cell("services-gross-revenue", label="Doanh thu cung cấp dịch vụ", code="01", row=12,
             quote="177.670.000.000", **table),
        cell("services-net-revenue", label=f"{revenue}<br>(10=01-02)", code="10", row=14,
             quote="177.661.419.641", **table),
    ]
    reports = pinned_report(rows)
    run = FinancialTaskExecutor(reports, "owner", monotonic() + 3, original_question=original)
    constraints = {"scope": "separate", "table": statement}
    inputs = {}
    for identity, metric, full_label in (
        ("profit", "gross_profit", profit),
        ("revenue", "Doanh thu cung cấp dịch vụ", revenue),
    ):
        inputs[identity] = await run(task(
            task_id=identity, metrics=[metric], constraints=constraints,
            interpreted_question=f"{full_label} sáu tháng đầu năm 2025",
        ), {})
    order = ["profit", "revenue"]
    result = await run(task(
        task_id="margin", operation="calculate", depends_on=order, metrics=["gross_profit"],
        interpreted_question=original, constraints={**constraints, "unit": "%"},
        parameters={"formula": "percent_of_total", "operands": order},
    ), inputs)

    assert result["status"] == "complete"
    assert "28,78 %" in result["answer"]
    calculation = result["calculation"]
    assert calculation["value"] == "28.782865173165049549"
    assert [proof["source_id"] for proof in calculation["operand_proofs"]] == [
        "services-profit", "services-net-revenue",
    ]
    assert reports.calls == []


def test_note_metric_recovery_declines_multiple_matching_lines_and_excluded_lines():
    from app.integrations.financial_query_tasks import _reconcile_printed_metric

    requested = task(
        metrics=["Chi phí lãi vay"], interpreted_question="Phí lãi vay ngân hàng sáu tháng 2025",
        constraints={"scope": "separate", "table": "notes", "section_ref": "V.24"},
    )
    line = cell(label="Phí lãi vay NH", section_ref="V.24", section_source_id="heading", statement="notes")
    question = "Phí lãi vay ngân hàng trong mục V.24 là bao nhiêu?"
    assert _reconcile_printed_metric(requested, question, [line]).metrics == ["Phí lãi vay NH"]
    duplicate = {**line, "source_id": "another-line", "row": line["row"] + 1}
    assert _reconcile_printed_metric(requested, question, [line, duplicate]) is requested
    assert _reconcile_printed_metric(requested, "Không lấy " + question, [line]) is requested


@pytest.mark.asyncio
@pytest.mark.parametrize(("same_scale", "unit"), [(True, None), (False, None), (True, "vnd")])
async def test_note_period_subtraction_keeps_printed_values_without_inventing_a_unit(same_scale, unit):
    source = {
        "unit": None, "statement": "notes", "label": "Phí lãi vay ngân hàng",
        "section_ref": "V.24", "section_source_id": "note-heading", "code": None,
        "source_kind": "registered_source_cell", "comparison_scale": "same-note-row",
        "unit_reason": "MISSING_SOURCE_UNIT_OWNERSHIP", "period_status": "VERIFIED",
    }
    current = cell("current", quote="3,683,561,615", period_start="2025-01-01",
                   note_period_header_id="header-current", **source)
    prior = cell("prior", "2024-06-30", quote="2,453,557,705", period_start="2024-01-01",
                 col=4, note_period_header_id="header-prior", **source)
    if not same_scale:
        prior["comparison_scale"] = "another-scale"
    distractor = {**current, "source_id": "wrong-note", "section_ref": "V.9", "quote": "9.999"}
    reports = pinned_report([current, prior, distractor])

    result = await executor(reports)(task(
        operation="calculate", metrics=[source["label"]],
        constraints={"scope": "separate", "table": "notes", "section_ref": "V.24", "unit": unit},
        time_scope={"kind": "comparison", "intervals": [
            {"start": "2025-01-01", "end": "2025-06-30"},
            {"start": "2024-01-01", "end": "2024-06-30"},
        ]},
        parameters={"formula": "subtract", "comparison": "difference",
                    "operands": ["2025-06-30", "2024-06-30"]},
    ), {})

    assert [turn["citations"][0]["source_id"] for turn in result["source_turns"]] == ["current", "prior"]
    assert "3.683.561.615" in result["answer"] and "2.453.557.705" in result["answer"]
    if same_scale and unit is None:
        assert result["status"] == "complete"
        assert result["calculation"]["value"] == "1230003910"
        assert result["calculation"]["unit"] is None
        assert "Chưa xác minh đơn vị của bảng" in result["answer"]
    else:
        assert result["status"] == "partial"
        assert "calculation" not in result
        assert "1.230.003.910" not in result["answer"]
    assert reports.calls == []


@pytest.mark.asyncio
async def test_bound_equality_returns_only_verified_facts_when_third_cell_is_missing():
    reports = pinned_report([cell(label="Cash movement"), cell("borrowings", label="Borrowings")])
    order = ["Cash movement", "Borrowings", "Equity"]

    result = await executor(reports)(task(
        operation="calculate", metrics=order,
        parameters={"formula": "subtract", "comparison": "equals", "operands": order},
    ), {})

    assert result["status"] == "partial" and "calculation" not in result
    assert "Chưa xác minh được ô nguồn cho: Equity." in result["answer"]
    assert [p["source_id"] for p in result["verified_numerics"]] == ["cell-a", "borrowings"]
    assert "999999" not in result["answer"]
    assert len(reports.calls) == 1


@pytest.mark.asyncio
async def test_balance_identity_does_not_substitute_equity_subtotal_for_aggregate():
    statement = "statement_of_financial_position"
    rows = [
        cell("assets", duration_months=None, statement=statement, label="Tổng cộng tài sản",
             code="270", quote="1.500"),
        cell("debt", duration_months=None, statement=statement, label="Nợ phải trả",
             code="300", quote="600"),
        cell("equity-subtotal", duration_months=None, statement=statement, label="Vốn chủ sở hữu",
             code="410", quote="900"),
    ]
    reports = pinned_report(rows)
    reports.outputs = [reports.public("equity-subtotal", "900")]
    order = ["tổng tài sản", "nợ phải trả", "vốn chủ sở hữu"]

    result = await executor(reports)(task(
        operation="calculate", metrics=order,
        time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "separate", "table": statement},
        parameters={"formula": "subtract", "comparison": "equals", "operands": order},
    ), {})

    assert result["status"] == "partial" and "calculation" not in result
    assert [proof["row_code"] for proof in result["verified_numerics"]] == ["270", "300"]
    assert "Mã dòng: 400" in reports.calls[0][2]

@pytest.mark.asyncio
@pytest.mark.parametrize(("operation", "scope", "pinned", "should_complete"), [
    ("compare", "separate", False, True),
    ("calculate", "separate", False, True),
    ("compare", "consolidated", False, False),
    ("compare", "separate", True, False),
])
async def test_period_comparison_uses_only_compatible_verified_report_cells(
    operation, scope, pinned, should_complete,
):
    current, prior = "2025-06-30", "2024-06-30"
    columns = {
        "label": "Tổng cộng tài sản", "duration_months": None, "statement": "statement_of_financial_position",
        "heading": "Bảng cân đối kế toán",
    }
    current_cell = cell("current-assets", current, quote="1.200", code="280", **columns)
    prior_cell = cell("prior-assets", prior, quote="1.000", code="270", scope=scope, **columns)
    reports = Reports(rows=[])
    reports.document.update(period_end=current, catalog_scope="separate")
    older = {**reports.document, "document_id": "report-prior", "sha256": "b" * 64,
             "period_end": prior, "catalog_scope": scope}
    reports.documents.append(older)
    reports._exact.documents[reports.document["document_id"]]["rows"] = [
        current_cell, cell("opening-assets", "2024-12-31", quote="950", code="280", col=4, **columns),
    ]
    reports._exact.documents[older["document_id"]] = {"sha256": older["sha256"], "rows": [prior_cell]}

    def publish(owner, document_id, source_id, **_options):
        assert owner
        row = next(row for row in reports._exact.documents[document_id]["rows"] if row["source_id"] == source_id)
        return reports.public(source_id, row["quote"], document_id=document_id)

    reports.answer_registered_cell = publish
    reports.error = ReportError(503, "FINANCIAL_REPORT_WORKER_UNAVAILABLE")
    request = task(
        operation=operation, metrics=["total_assets"],
        time_scope={"kind": "comparison", "intervals": [{"date": current}, {"date": prior}]},
        parameters={"comparison": "percent_change", "operands": [current, prior],
                    **({"formula": "percent_change"} if operation == "calculate" else {})},
        constraints={"scope": "separate", "unit": "%",
                     **({"document_id": reports.document["document_id"]} if pinned else {})},
    )
    question = "Tổng tài sản thay đổi bao nhiêu tiền và bao nhiêu phần trăm giữa hai kỳ?"
    run = FinancialTaskExecutor(reports, "owned-conversation", monotonic() + 3, original_question=question)
    result = await run(request, {})
    if should_complete:
        assert result["status"] == "complete"
        calculation = result["calculation"]
        assert calculation["value"] == "20.0"
        assert calculation["absolute_change"] == {"value": "200", "unit": "vnd"}
        assert [(p["source_id"], p["row_code"]) for p in calculation["operand_proofs"]] == [
            ("current-assets", "280"), ("prior-assets", "270"),
        ]
        assert [turn["document_id"] for turn in result["source_turns"]] == [
            reports.document["document_id"], older["document_id"],
        ]
        assert not reports.calls
    else:
        assert result["status"] == "partial"
        assert "calculation" not in result


def test_equity_total_only_for_the_same_verified_balance_column():
    from app.integrations.financial_query_tasks import _balance_equity_total

    request = task(metrics=["Vốn chủ sở hữu"], constraints={"scope": "separate"})
    total = dict(
        heading="BẢNG CÂN ĐỐI KẾ TOÁN", label="VỐN CHỦ SỞ HỮU", day="2025-06-30",
        unit="vnd", scope="separate", page=8, table_id="a", col=4, row=3, code="400",
        source_id="t1", quote="100.000",
    )
    sub = dict(total, code="410", source_id="t2", row=4)
    assert _balance_equity_total(request, [sub, total], "Vốn chủ sở hữu?") == [total]
    assert len(_balance_equity_total(request, [sub, total], "Xem mã 410")) == 2
    for change in (
        dict(unit="usd"), dict(quote="99.000"), dict(col=2), dict(day="2024-06-30"),
        dict(table_id="b"), dict(scope="consolidated"), dict(label="Vốn góp"), dict(row=1),
    ):
        assert len(_balance_equity_total(request, [dict(sub, **change), total], "")) == 2


@pytest.mark.asyncio
async def test_matching_total_is_published_without_worker_and_rechecks_pdf():
    reports = Reports()
    scope = dict(
        duration_months=None, statement="statement_of_financial_position",
        heading="Bảng cân đối kế toán riêng", label="Vốn chủ sở hữu",
    )
    rows = [cell("total", code="400", row=3, **scope), cell("sub", code="410", row=4, **scope)]
    reports._exact.documents[reports.document["document_id"]].update(rows=rows, duration_rows=[])
    reports.answer_registered_cell = lambda owner, document, source_id, **kw: reports.public(source_id)
    result = await executor(reports)(task(
        metrics=["Vốn chủ sở hữu"], time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "separate"}, interpreted_question="Vốn chủ sở hữu là bao nhiêu?",
    ), {})
    assert result["status"] == "complete"
    assert result["verified_numeric"]["source_id"] == "total"
    assert not reports.calls and reports._exact.pdf_reads > 0
