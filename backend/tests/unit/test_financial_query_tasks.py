"""Typed adapter controls with simulated worker; not live provider quality tests."""

import asyncio
from copy import deepcopy
from datetime import date
from threading import Event, Lock
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.integrations.financial_query_tasks import FinancialTaskExecutor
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
                        "value": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"}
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

    def ask_planned(self, owner, document_id, requested, operands=()):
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
async def test_derived_decimal_uses_signed_source_cells_and_unit_conversion_not_worker_prose(
    prior_unit, expected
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
async def test_unproved_duration_or_unit_calls_whole_calculation_once_and_requires_review():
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
async def test_bound_two_period_subtraction_uses_explicit_order_without_dependencies():
    reports = pinned_report([cell(), cell("prior", "2024-06-30", quote="(300)")])
    time_scope = {
        "kind": "comparison", "intervals": [
            {"start": "2025-01-01", "end": "2025-06-30"},
            {"start": "2024-01-01", "end": "2024-06-30"},
        ],
    }
    order = ["2024-06-30", "2025-06-30"]
    run = executor(reports)
    result = await run(task(
        operation="calculate", time_scope=time_scope,
        parameters={"formula": "subtract", "operands": order},
    ), {})

    assert result["status"] == "complete"
    assert result["calculation"]["value"] == "-1500"
    assert [p["day"] for p in result["calculation"]["operand_proofs"]] == order
    assert reports.calls == []

    result = await run(task(
        operation="calculate", time_scope=time_scope,
        parameters={"formula": "subtract", "operands": ["2024-12-31", "2025-06-30"]},
    ), {})
    assert result["status"] == "review_required" and "calculation" not in result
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
