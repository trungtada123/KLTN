import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import type { FinancialReportTurn } from "../../src/api/financialReportsApi";
import type { PlanClarification, QueryResponse, QuerySection } from "../../src/types/api";
import { PlanQueryResult } from "../../src/features/chat/ChatConversationPage";
import { PlanClarificationForm } from "../../src/features/chat/PlanClarificationForm";
import { EvidencePage } from "../../src/features/evidence/EvidencePage";

const clarification: PlanClarification = {
  question: "Bạn muốn báo cáo riêng hay hợp nhất?",
  fields: ["scope"], task_ids: ["financial-a"],
  options: [{ label: "Báo cáo riêng", value: "separate" }, { label: "Hợp nhất", value: "consolidated" }],
};
const worker: FinancialReportTurn = {
  turn_id: "original-worker-turn", revision: 7, document_id: "report-a", status: "draft",
  answer: "Số nguồn gốc: 120 đồng; cần người kiểm tra.", options: [],
  citations: [{ source_id: "original-source", page: 12, quote: "120", table_id: "table-a" }],
};
const base: QueryResponse = {
  trace_id: "trace-a", status: "partial", answer: "Kết quả tổng hợp", claims: [], warnings: [],
  dataset_snapshot_id: "snapshot-a", conversation_id: "conversation-a", turn_id: "conversation-turn-a",
};

function renderResult(result: QueryResponse, current = true, retry = false) {
  return renderToStaticMarkup(<MemoryRouter><PlanQueryResult result={result} current={current}
    documents={[{ document_id: "report-a", title: "Báo cáo tài chính riêng", sha256: "hash-a", ticker: "AAA",
      period: "2025", provenance: "research_bundle", status: "ready" }]}
    financialRetry={retry ? () => ({ label: "Thử lại", submit: () => undefined }) : undefined}
    onFinancialReply={() => undefined} onPlanReply={() => undefined}
    onFinancialAlternative={() => undefined} /></MemoryRouter>);
}

describe("plan results", () => {
  it("labels simulated market data without marking cached SSI as simulated", () => {
    const market: QuerySection = {
      task_id: "market-a", service: "market", status: "complete",
      answer: "Giá thị trường: 40 đồng.", claims: [{ source: "fixture", value: 40 }],
      warnings: ["fixture_mode"], dataset_snapshot_id: "fixture-core-v0",
    };
    const result = { ...base, sections: [market], synthesis: { answer: market.answer, source_refs: [] } };
    const html = renderResult(result);
    expect(html).toContain("Dữ liệu thị trường mô phỏng");
    expect(html).toContain("Tổng hợp có dữ liệu thị trường mô phỏng");
    const cached = renderResult({ ...result, sections: [{ ...market, claims: [{ source: "ssi-fcdata-cache", value: 40 }] }] });
    expect(cached).not.toContain("mô phỏng");
  });

  it("keeps market, news and original PDF sources visible in one answer", () => {
    const html = renderResult({ ...base, sections: [
      { task_id: "market-a", service: "market", status: "complete", answer: "Giá thị trường: 40 đồng.", claims: [], warnings: [] },
      { task_id: "news-a", service: "news", status: "source_limited", answer: "Tin tức mới chưa đủ nguồn.", claims: [], warnings: [] },
      { task_id: "financial-a", service: "financial", status: "review_required", answer: "Số báo cáo cần đối chiếu riêng.", claims: [], warnings: [], source_turns: [worker] },
    ] });
    expect(html).toContain("Giá thị trường: 40 đồng.");
    expect(html).toContain("Tin tức mới chưa đủ nguồn.");
    expect(html).toContain("Số báo cáo cần đối chiếu riêng.");
    expect(html).toContain(worker.answer);
    expect(html).toContain("Trang 12");
    expect(html).toContain("Mở nguồn PDF");
    expect(html).toContain("Bản nháp · Cần người kiểm tra");
    expect(html).not.toContain('aria-label="Tổng hợp"');
  });

  it.each([true, false])("shows the synthesis before the original evidence (%s current)", (current) => {
    const html = renderResult({ ...base, synthesis: {
      answer: "Đây là phần tổng hợp.\n\nNguồn chi tiết nằm bên dưới.",
      source_refs: ["audit-only-ref"],
    }, sections: [
      { task_id: "market-a", service: "market", status: "complete", answer: "Giá thị trường: 40 đồng.", claims: [], warnings: [] },
      { task_id: "financial-a", service: "financial", status: "review_required", answer: worker.answer, claims: [], warnings: [], source_turns: [worker] },
    ] }, current);

    expect(html).toContain('aria-label="Tổng hợp"');
    expect(html).toContain("<p>Đây là phần tổng hợp.</p><p>Nguồn chi tiết nằm bên dưới.</p>");
    expect(html).toContain("Giá thị trường: 40 đồng.");
    expect(html.indexOf("Đây là phần tổng hợp.")).toBeLessThan(html.indexOf("Giá thị trường: 40 đồng."));
    expect(html).toContain("Trang 12");
    expect(html).toContain("Mở nguồn PDF");
    expect(html).not.toContain("audit-only-ref");
  });

  it.each([
    ["unavailable", "request_deadline", [], "Hết thời gian xử lý"],
    ["unavailable", "domain_execution_error", [], "Dịch vụ tạm gián đoạn"],
    ["source_limited", "dependency_not_complete", [], "Thiếu kết quả từ bước trước"],
    ["source_limited", undefined, [], "Chưa đủ nguồn"],
    ["source_limited", undefined, ["market_calculation_input_unavailable"], "Chưa đủ dữ liệu để tính"],
  ])("shows the cause for %s / %s while keeping completed PDF evidence", (status, reason, warnings, title) => {
    const html = renderResult({ ...base, sections: [
      { task_id: "market-a", service: "market", status, reason, answer: "Kết quả thị trường", claims: [], warnings },
      { task_id: "financial-a", service: "financial", status: "complete", answer: worker.answer, claims: [], warnings: [], source_turns: [worker] },
    ] }, false);

    expect(html).toContain(title);
    expect(html).not.toContain("Có giới hạn dữ liệu");
    expect(html).toContain("Mở nguồn PDF");
  });

  it("keeps a successful fallback result marked complete", () => {
    const html = renderResult({ ...base, status: "success", warnings: ["ai_query_planner_fallback"], sections: [
      { task_id: "market-a", service: "market", status: "complete", answer: "Giá thị trường: 40 đồng.", claims: [], warnings: [] },
    ] });
    expect(html).toContain("Hoàn thành");
    expect(html).not.toContain("Có giới hạn dữ liệu");
  });

  it("explains when fallback processing skipped part of the request", () => {
    const html = renderResult({ ...base, warnings: ["ai_query_planner_partial_fallback"], sections: [
      { task_id: "market-a", service: "market", status: "complete", answer: "Giá thị trường: 40 đồng.", claims: [], warnings: [] },
    ] });
    expect(html).toContain("Một số yêu cầu trong câu hỏi chưa được xử lý");
    expect(html).toContain("Giá thị trường: 40 đồng.");
  });

  it("shows identical source-free financial outages once while preserving distinct failures and evidence", () => {
    const outage: QuerySection = {
      task_id: "financial-a", service: "financial", status: "unavailable", answer: "Chưa kết nối được bộ xử lý.",
      claims: [], warnings: ["FINANCIAL_REPORT_WORKER_UNAVAILABLE"],
    };
    const html = renderResult({ ...base, sections: [
      outage,
      { ...outage, task_id: "financial-b" },
      { ...outage, task_id: "financial-c", answer: "Đã hết thời gian chờ báo cáo.", warnings: ["financial_worker_timeout"] },
      { ...outage, task_id: "financial-d", status: "complete", answer: worker.answer, warnings: [], source_turns: [worker] },
      { task_id: "market-a", service: "market", status: "complete", answer: "Giá thị trường: 40 đồng.", claims: [], warnings: [] },
    ] });
    expect(html.match(/Chưa kết nối được bộ xử lý\./g)).toHaveLength(1);
    expect(html).toContain("Đã hết thời gian chờ báo cáo.");
    expect(html).toContain("Mở nguồn PDF");
    expect(html).toContain("Giá thị trường: 40 đồng.");
  });

  it("shows the known outage before a generic source limitation", () => {
    const html = renderResult({ ...base, sections: [{
      task_id: "news-a", service: "news", status: "unavailable", answer: "Chưa tải được tin mới.", claims: [],
      warnings: ["query_section_source_limited", "news_discovery_unavailable"],
    }] });
    expect(html).toContain("Chưa cập nhật được tin mới");
    expect(html).not.toContain("Các nguồn đã kiểm chưa đủ bằng chứng");
  });

  it("keeps planned worker candidates and only shows a supported retry on the current turn", () => {
    const unavailable = { ...worker, status: "temporarily_unavailable" as const, answer: "Bộ xử lý đang gián đoạn.", citations: [],
      candidate_sources: worker.citations, candidate_pdf_available: true };
    const result: QueryResponse = { ...base, sections: [{
      task_id: "financial-a", service: "financial", status: "unavailable", answer: unavailable.answer,
      claims: [], warnings: ["FINANCIAL_REPORT_WORKER_UNAVAILABLE"], source_turns: [unavailable],
    }] };
    const html = renderResult(result, true, true);
    expect(html).toContain("Thử lại</button>");
    expect(html).toContain("Xem đoạn và PDF");
    expect(renderResult(result, false, true)).not.toContain("Thử lại</button>");
    expect(renderResult(result, true, false)).not.toContain("Thử lại</button>");
  });

  it("preserves calculation wrapper and every worker source without presenting a draft as verified", () => {
    const second = { ...worker, turn_id: "second-worker-turn", revision: 3, answer: "Số nguồn thứ hai: 100 đồng." };
    const result: QueryResponse = { ...base, sections: [{
      task_id: "financial-a", service: "financial", status: "complete", answer: "Chênh lệch dự thảo: 20 đồng.",
      claims: [], warnings: [], calculation: { formula: "subtract", value: "20" }, source_turns: [worker, second],
    }] };
    const snapshot = JSON.stringify(result);
    const html = renderResult(result);
    expect(html).toContain("Chênh lệch dự thảo: 20 đồng.");
    expect(html).toContain(worker.answer);
    expect(html).toContain(second.answer);
    expect(html.indexOf("Chưa xác nhận kết quả tính")).toBeLessThan(html.indexOf("20 đồng"));
    expect(html).not.toContain("Hoàn thành");
    expect(JSON.stringify(result)).toBe(snapshot);
  });

  it.each([
    { proofKinds: ["registered_source_cell", "registered_source_cell"], comparison: undefined, verified: true },
    { proofKinds: ["pinned_exact_cell", "pinned_exact_cell"], comparison: undefined, verified: true },
    { proofKinds: ["registered_source_cell", "pinned_exact_cell"], comparison: undefined, verified: true },
    { proofKinds: ["registered_split_cell", "pinned_exact_cell"], comparison: undefined, verified: true },
    { proofKinds: ["draft_cell", "pinned_exact_cell"], comparison: undefined, verified: false },
    { proofKinds: ["registered_source_cell", "registered_source_cell", "registered_source_cell"], comparison: { kind: "equals", matches: false }, verified: true },
    { proofKinds: ["registered_source_cell", "registered_source_cell"], comparison: { kind: "equals", matches: true }, verified: false },
    { proofKinds: ["registered_source_cell", "registered_source_cell", "registered_source_cell"], comparison: { kind: "equals" }, verified: false },
  ])("uses verification for certified operands ($proofKinds, $comparison)", ({ proofKinds, comparison, verified }) => {
    const sources = proofKinds.map((_, index) => ({ ...worker, turn_id: `worker-${index}`, revision: index + 1 }));
    const html = renderResult({ ...base, sections: [{
      task_id: "financial-a", service: "financial", status: "complete", answer: "Chênh lệch là 20 đồng.",
      claims: [], warnings: [], source_turns: sources,
      calculation: {
        formula: "subtract", value: "20", comparison,
        operand_proofs: proofKinds.map((kind, index) => ({ kind, source_id: `source-${index}` })),
      },
    }] });
    expect(html).toContain("Chênh lệch là 20 đồng.");
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(sources.length);
    expect(html.includes("Chưa xác nhận kết quả tính")).toBe(!verified);
    expect(html.includes("Đã đối chiếu nguồn PDF")).toBe(verified);
  });

  it.each([
    { formula: "mean", count: 3, factor: undefined, verified: true },
    { formula: "add", count: 4, factor: undefined, verified: true },
    { formula: "mean", count: 5, factor: undefined, verified: false },
    { formula: "multiply", count: 1, factor: "1.5", verified: true },
    { formula: "multiply", count: 1, factor: undefined, verified: false },
  ])("keeps formula-specific evidence for $formula with $count cells", ({ formula, count, factor, verified }) => {
    const sources = Array.from({ length: count }, (_, index) => ({ ...worker, turn_id: `worker-${index}` }));
    const html = renderResult({ ...base, sections: [{
      task_id: "financial-a", service: "financial", status: "complete", answer: "Kết quả là 180 đồng.",
      claims: [], warnings: [], source_turns: sources,
      calculation: {
        formula, value: "180", factor,
        operand_proofs: sources.map((source) => ({ kind: "pinned_exact_cell", source_id: source.turn_id })),
      },
    }] });
    expect(html).toContain("Kết quả là 180 đồng.");
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(count);
    expect(html.includes("Chưa xác nhận kết quả tính")).toBe(!verified);
    expect(html.includes("Đã đối chiếu nguồn PDF")).toBe(verified);
  });

  it("groups same-report lookups and their calculation without repeating the operands", () => {
    const second = { ...worker, turn_id: "second-worker-turn", revision: 3,
      answer: "Số kỳ trước là 100 đồng.",
      citations: [{ source_id: "previous", quote: "100", page: 12, col: 6 }] };
    const first: QuerySection = {
      task_id: "a", service: "financial", status: "complete", answer: worker.answer,
      claims: [], warnings: [], source_turns: [worker],
    };
    const html = renderResult({ ...base, sections: [
      first,
      { ...first, task_id: "b", answer: second.answer, source_turns: [second] },
      { ...first, task_id: "difference",
        answer: [worker.answer, second.answer, "Chênh lệch là 20 đồng."].join("\n\n"),
        source_turns: [worker, second],
        calculation: { formula: "subtract", operand_proofs: [{ kind: "registered_source_cell" }, { kind: "registered_source_cell" }] } },
    ] });
    expect(html.match(/Báo cáo đã chọn:/g)).toHaveLength(1);
    expect(html.match(/Đã đối chiếu nguồn PDF/g)).toHaveLength(1);
    expect(html.match(/Số nguồn gốc: 120/g)).toHaveLength(1);
    expect(html.match(/Số kỳ trước là 100/g)).toHaveLength(1);
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(2);
    expect(html).toContain("Chênh lệch là 20 đồng.");
  });

  it("keeps a missing calculation and deduplicates identical source candidates within one report", () => {
    const shared = { source_id: "same-snippet", quote: "Đoạn giống nhau.", page: 33 };
    const first: FinancialReportTurn = {
      ...worker, status: "review_required", answer: "Chưa xác minh đúng ô nguồn.",
      citations: [], candidate_sources: [shared], candidate_pdf_available: true,
    };
    const second: FinancialReportTurn = {
      ...first, turn_id: "second", revision: 2,
      candidate_sources: [shared, { source_id: "other-snippet", quote: "Đoạn khác.", page: 33 }],
    };
    const section: QuerySection = {
      task_id: "operand-1", service: "financial", status: "review_required", answer: first.answer,
      claims: [], warnings: [], source_turns: [first],
    };
    const html = renderResult({ ...base, query_plan: {
      tasks: [{ task_id: "difference", operation: "calculate", depends_on: ["operand-1", "operand-2"] }],
    }, sections: [
      section, { ...section, task_id: "operand-2", source_turns: [second] },
      { ...section, task_id: "difference", status: "source_limited", reason: "dependency_not_complete",
        answer: "Chưa có kết quả nguồn cần thiết để hoàn tất phần này.", source_turns: [] },
    ] });
    expect(html.match(/Báo cáo đã chọn:/g)).toHaveLength(1);
    expect(html.match(/Chưa xác minh đúng ô nguồn\./g)).toHaveLength(1);
    expect(html).toContain("Chưa thể hoàn tất phép tính vì chưa xác minh đủ số liệu nguồn.");
    expect(html).not.toContain("Thiếu kết quả từ bước trước");
    expect(html.match(/Trang 33/g)).toHaveLength(1);
    expect(html).toContain("Đoạn tham khảo trong PDF (2)");
    expect(html.match(/Xem đoạn và PDF/g)).toHaveLength(2);
    expect(html).toContain("Đoạn giống nhau.");
    expect(html).toContain("Đoạn khác.");
  });

  it.each([
    ["report_missing", "Thiếu báo cáo được yêu cầu"],
    ["report_unresolved", "Chưa xác định được báo cáo phù hợp"],
    ["pdf_unavailable", "Chưa đọc được báo cáo"],
    ["insufficient_evidence", "Chưa đủ căn cứ trong báo cáo"],
    ["analysis_unavailable", "Phân tích báo cáo bị gián đoạn"],
    ["draft_unverified", "Chưa hoàn tất phần diễn đạt"],
  ] as const)("gives a financial-specific status for %s even without citations", (stop, title) => {
    const html = renderResult({ ...base, dataset_snapshot_id: "not_queried", sections: [{
      task_id: "financial-stop", service: "financial", status: "source_limited",
      answer: "Lý do theo bước thực hiện.", warnings: [], claims: [], financial_stop: stop,
    }] }, false);
    expect(html).toContain(title);
    expect(html).toContain("Lý do theo bước thực hiện.");
    expect(html).not.toContain("Chưa đủ nguồn");
    expect(html).not.toContain("Đoạn tham khảo");
  });

  it("shows an available edition only as an explicitly dated follow-up choice", () => {
    const missing: QuerySection = {
      task_id: "financial-missing", service: "financial", status: "source_limited",
      answer: "Kho chưa có BCTC hợp nhất TCB năm 2035.", warnings: [], claims: [],
      financial_stop: "report_missing",
      financial_alternative: {
        title: "BCTC hợp nhất TCB năm 2025", period_end: "2025-12-31", document_id: "tcb-2025",
        question: "Cho mình xem tổng tài sản theo BCTC hợp nhất TCB năm 2025.",
      },
    };
    const html = renderResult({ ...base, sections: [missing] });
    expect(html).toContain("Kho chưa có BCTC hợp nhất TCB năm 2035.");
    expect(html).toContain("Xem BCTC hợp nhất TCB năm 2025 (31/12/2025)");
    expect(html).not.toContain("Mở nguồn PDF");
    expect(html).not.toContain("Đoạn tham khảo");
  });

  it("renders at most three distinct excerpts across reports, outside verified citations", () => {
    const first: FinancialReportTurn = {
      ...worker, turn_id: "a", report_title: "BCTC Công ty A", report_period: "Năm 2025",
      status: "insufficient_evidence",
      answer: "Chưa xác nhận nguyên nhân tăng.",
      candidate_pdf_available: true,
      candidate_sources: [
        { ...worker.citations[0]!, source_id: "candidate-duplicates-verified" },
        { source_id: "policy", quote: "Bối cảnh hữu ích.", page: 47 },
        { source_id: "same-content", quote: "Bối cảnh  hữu ích.", page: 47 },
        { source_id: "second", quote: "Đoạn thứ hai.", page: 48 },
      ],
    };
    const second: FinancialReportTurn = {
      ...worker, turn_id: "b", document_id: "report-b", report_title: "BCTC Công ty B",
      status: "temporarily_unavailable", answer: "Đã tìm đoạn PDF. AI chưa đọc xong.", citations: [],
      candidate_pdf_available: true,
      candidate_sources: [
        { source_id: "other", quote: "Đoạn thứ ba.", page: 1 },
        { source_id: "last", quote: "Đoạn ngoài giới hạn.", page: 2 },
      ],
    };
    const sections: QuerySection[] = [{
      task_id: "financial-a", service: "financial", status: "source_limited", claims: [], warnings: [],
      answer: first.answer, financial: first, financial_stop: "insufficient_evidence",
    }, {
      task_id: "financial-b", service: "financial", status: "unavailable", claims: [], warnings: [],
      answer: second.answer, financial: second, financial_stop: "analysis_unavailable",
    }];
    const html = renderResult({ ...base, sections }, false);
    expect(html).toContain("Chưa đủ căn cứ trong báo cáo");
    expect(html).toContain("Phân tích báo cáo bị gián đoạn");
    expect(html).toContain("BCTC Công ty A · Năm 2025 · Trang 47");
    expect(html.match(/Xem đoạn và PDF/g)).toHaveLength(3);
    expect(html.match(/Bối cảnh hữu ích\./g)).toHaveLength(1);
    expect(html).not.toContain("Bối cảnh  hữu ích.");
    expect(html).not.toContain("Đoạn ngoài giới hạn.");
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(1);
  });

  it("keeps report identities and mixed-domain ordering for repeated values", () => {
    const first: QuerySection = {
      task_id: "a", service: "financial", status: "complete", answer: worker.answer,
      claims: [], warnings: [], source_turns: [worker],
    };
    const otherReport = { ...worker, document_id: "report-b", turn_id: "other",
      citations: [{ source_id: "other-address", quote: "120", page: 8 }] };
    const html = renderResult({ ...base, sections: [
      { ...first, source_turns: [worker, otherReport], answer: "Cả hai báo cáo có số liệu bằng nhau." },
      { task_id: "news", service: "news", status: "complete", answer: "Tin tức có nguồn.", claims: [], warnings: [] },
      { ...first, task_id: "next", answer: "Một phần độc lập về báo cáo." },
    ] });
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(3);
    expect(html.match(/Báo cáo đã chọn:/g)).toHaveLength(2);
    expect(html.match(/Số nguồn gốc: 120/g)).toHaveLength(3);
    expect(html.indexOf("Cả hai báo cáo có số liệu bằng nhau.")).toBeLessThan(html.indexOf("Tin tức có nguồn."));
    expect(html.indexOf("Tin tức có nguồn.")).toBeLessThan(html.indexOf("Một phần độc lập về báo cáo."));
  });

  it("identifies unverified financial calculation inputs while keeping the PDF available", () => {
    const section: QuerySection = {
      task_id: "financial-a", service: "financial", status: "review_required", answer: "Chưa xác minh được phép tính.",
      claims: [], warnings: ["financial_calculation_operands_or_units_unverified"], source_turns: [worker],
    };
    const html = renderResult({ ...base, sections: [section] });
    expect(html).toContain("Cần đối chiếu các ô số hoặc đơn vị");
    expect(html).toContain("Mở nguồn PDF");
  });

  it("shows plan clarification even when there are no executable sections", () => {
    const html = renderResult({ ...base, sections: [], clarification });
    expect(html).toContain(clarification.question);
    expect(html).toContain("Báo cáo riêng</button>");
    expect(html).toContain("Thông tin làm rõ");
    expect(html).toContain("Gửi làm rõ");
  });

  it("disables historical plan choices and freeform submission", () => {
    const html = renderResult({ ...base, sections: [], clarification }, false);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Báo cáo riêng<\/button>/);
    expect(html).toMatch(/<input[^>]*disabled=""/);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Gửi làm rõ<\/button>/);
  });

  it("hides unsupported server options and keeps a typed clarification available", () => {
    const html = renderToStaticMarkup(<PlanClarificationForm
      clarification={{ ...clarification, supported_option_indices: [1] }} turnId="conversation-turn-a"
      disabled={false} onReply={() => undefined} />);
    expect(html).not.toContain("Báo cáo riêng</button>");
    expect(html).toContain("Hợp nhất</button>");
    expect(html).toContain("Thông tin làm rõ");
  });

  it("keeps old worker clarification choices separate from plan choices", () => {
    const source = { ...worker, status: "clarify" as const, answer: "Chọn chỉ tiêu trên PDF", options: [{ id: "worker-option", label: "Chỉ tiêu từ PDF" }] };
    const response = { ...base, sections: [{ task_id: "financial-a", service: "financial" as const, status: "clarify", answer: source.answer, claims: [], warnings: [], financial: source }], clarification };
    const current = renderResult(response);
    expect(current).toContain("Chỉ tiêu từ PDF</button>");
    expect(current).toContain("Báo cáo riêng</button>");
    const historical = renderResult(response, false);
    expect(historical).not.toContain("Chỉ tiêu từ PDF</button>");
    expect(historical).toContain("Chọn chỉ tiêu trên PDF");
  });
});

function renderTrace(result: QueryResponse) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["trace", "trace-a"], result);
  const html = renderToStaticMarkup(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/evidence/trace-a"]}>
    <Routes><Route path="/evidence/:traceId" element={<EvidencePage />} /></Routes>
  </MemoryRouter></QueryClientProvider>);
  client.clear();
  return html;
}

describe("evidence access notice", () => {
  it.each([true, false])("describes the actual owner scope (%s)", (ownerScoped) => {
    const html = renderTrace({ ...base, owner_scoped: ownerScoped });
    if (ownerScoped) {
      expect(html).toContain("Nguồn của cuộc trò chuyện riêng");
      expect(html).not.toContain("bất kỳ ai có URL");
    } else {
      expect(html).toContain("bất kỳ ai có URL");
    }
  });

  it.each([
    ["ai_query_unavailable_TimeoutError", "hết thời gian xác định yêu cầu trước khi truy vấn dữ liệu"],
    ["ai_query_planner_unavailable", "Dịch vụ AI chưa xử lý được yêu cầu ở bước chọn chức năng"],
    ["ai_query_planner_rate_limited", "Dịch vụ AI đang giới hạn lượt gọi"],
    ["ai_query_plan_invalid", "Hệ thống chưa kiểm tra thành công kế hoạch truy vấn"],
  ])("describes the actual planning issue (%s)", (warning, label) => {
    const html = renderTrace({ ...base, warnings: [warning] });
    expect(html).toContain(label);
    expect(html).not.toContain("Một bước xử lý hoặc nguồn dữ liệu còn hạn chế");
  });

  it("recovers old section reasons when the trace has no top-level warning", () => {
    const html = renderTrace({ ...base, sections: [
      { task_id: "market-a", service: "market", status: "unavailable", reason: "request_deadline", answer: "", claims: [], warnings: [] },
    ] });
    expect(html).toContain("chưa xử lý xong trong thời gian chờ");
  });
});
