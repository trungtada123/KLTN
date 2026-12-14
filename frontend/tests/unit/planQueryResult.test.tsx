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

function renderResult(result: QueryResponse, current = true, retry = false, question?: string) {
  return renderToStaticMarkup(<MemoryRouter><PlanQueryResult result={result} current={current} question={question}
    documents={[{ document_id: "report-a", title: "Báo cáo tài chính riêng", sha256: "hash-a", ticker: "AAA",
      period: "2025", provenance: "research_bundle", status: "ready" }]}
    financialRetry={retry ? () => ({ label: "Thử lại", submit: () => undefined }) : undefined}
    onFinancialReply={() => undefined} onPlanReply={() => undefined}
    onFinancialAlternative={() => undefined} /></MemoryRouter>);
}

const priceComparison: QuerySection = {
  task_id: "market-compare", service: "market", status: "complete", answer: "Tìm thấy 2 dòng dữ liệu thị trường.",
  claims: [], warnings: [], market_query: {
    columns: [
      { name: "ticker", description: "Mã chứng khoán của cổ phiếu", kind: "text", unit: "văn bản" },
      { name: "start_date", description: "Ngày giao dịch đầu kỳ khoảng một tháng trước", kind: "date", unit: "ngày" },
      { name: "close_start", description: "Giá đóng cửa tại phiên giao dịch đầu kỳ", kind: "number", unit: "đồng mỗi cổ phiếu" },
      { name: "end_date", description: "Ngày giao dịch gần nhất cuối kỳ", kind: "date", unit: "ngày" },
      { name: "close_end", description: "Giá đóng cửa tại phiên giao dịch gần nhất", kind: "number", unit: "đồng mỗi cổ phiếu" },
      { name: "percent_return", description: "Tỷ suất sinh lợi trong khoảng một tháng", kind: "number", unit: "phần trăm" },
    ],
    rows: [
      { ticker: "FPT", start_date: "2026-10-20T00:00:00+07:00", close_start: "57400.000000",
        end_date: "2026-11-20T00:00:00+07:00", close_end: "45000.000000", percent_return: "-21.60278745644599303100" },
      { ticker: "VCB", start_date: "2026-10-20T00:00:00+07:00", close_start: "55800.000000",
        end_date: "2026-11-20T00:00:00+07:00", close_end: "50200.000000", percent_return: "-10.03584229390681003600" },
    ],
    row_count: 2, interpretation: "Hai mốc đóng cửa", assumptions: ["Giá chưa điều chỉnh"],
    verification: "read_only_sql_execution", source_context: { history_snapshot_id: "snapshot-prices",
      history_as_of: "2026-11-21T13:49:54+00:00", observation_as_of: "2026-11-21T15:23:20+00:00", observations_immutable: false },
  },
};

const dailySeries: QuerySection = {
  ...priceComparison,
  market_query: {
    ...priceComparison.market_query!,
    columns: [
      { name: "ticker", description: "Mã", kind: "text", unit: "" },
      { name: "trading_day", description: "Ngày giao dịch", kind: "date", unit: "" },
      { name: "close", description: "Giá đóng cửa", kind: "number", unit: "đồng/cổ phiếu" },
    ],
    rows: Array.from({ length: 42 }, (_, index) => ({
      ticker: index % 2 === 0 ? "AAA" : "BBB",
      trading_day: `2026-11-${String(Math.floor(index / 2) + 1).padStart(2, "0")}`,
      close: 10000 + index,
    })),
    row_count: 42,
    narrative: "AAA tăng trong kỳ. BBB giảm.",
    interpretation: "Giá đóng cửa theo phiên",
  },
};

describe("plan results", () => {
  it("keeps original and adjusted SSI prices distinct, with their precision and evidence", () => {
    const claims = ["Giá đóng cửa gốc: **72.400 đồng/cổ phiếu**.",
      "Giá đóng cửa đã điều chỉnh: **64.337,9161 đồng/cổ phiếu**."].map(statement => ({
      statement, ticker: "FPT", source: "SSI FCData V3 Parquet",
    }));
    const section: QuerySection = {
      task_id: "price", service: "market", status: "complete", claims, warnings: [],
      answer: ["**FPT · phiên 09/09/2026**", ...claims.map(c => c.statement),
        "Nguồn: SSI FCData V3 · Parquet ngày (1D)."].join("\n\n"),
    };
    const render = (s: QuerySection) => renderResult({ ...base, status: "success", sections: [s] });
    const html = render(section);
    expect(html).toContain("market-quote-session");
    expect(html).toContain("Phiên 09/09/2026");
    expect(html).toContain("72.400");
    expect(html).toContain("64.337,9161");
    expect(html).toContain("Bằng chứng");
    const annotated = render({ ...section, answer: section.answer + "\n\nDữ liệu đang cập nhật." });
    expect(annotated).not.toContain("market-quote-session");
    expect(annotated).toContain("Dữ liệu đang cập nhật.");
    expect(render({ ...section, claims: claims.slice(0, 1) })).not.toContain("market-quote-session");
  });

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

  it("renders arbitrary Market SQL columns, source context and missing values", () => {
    const html = renderResult({ ...base, status: "success", sections: [{
      task_id: "market", service: "market", status: "complete", answer: "2 dòng kết quả", claims: [], warnings: [],
      market_query: { columns: [
        { name: "ticker", description: "Mã cổ phiếu", kind: "text", unit: "" },
        { name: "custom_spread", description: "Biên độ tùy chọn", kind: "number", unit: "VND" },
      ], rows: [{ ticker: "HPG", custom_spread: "300" }, { ticker: "FPT", custom_spread: null }],
        row_count: 2, interpretation: "Biên độ từ SQL", assumptions: ["Giá chưa điều chỉnh"],
        verification: "read_only_sql_execution" },
    }] });
    expect(html).toContain("Biên độ tùy chọn");
    expect(html).toContain("<small>VND</small>");
    expect(html).toContain(">300</td>");
    expect(html).toContain(">—</td>");
    expect(html).toContain("Giá chưa điều chỉnh");
    expect(html).not.toContain("Chưa có nhận định đủ điều kiện");
  });

  it("shows a short Market paragraph before figures by default for current and saved responses", () => {
    const query = priceComparison.market_query!;
    const narrative = "FPT giảm 21,60%. VCB giảm 10,04% trong cùng kỳ.";
    const market = { ...priceComparison, market_query: { ...query, narrative },
      warnings: ["market_interpretation_unavailable"] };
    const html = renderResult({ ...base, status: "success", sections: [market],
      synthesis: { answer: "Tóm tắt cũ của cùng dữ liệu", source_refs: [] } }, false);
    expect(html).toContain('<div class="market-answer-narrative"><p>' + narrative);
    expect(html).toContain('<details class="chat-trace-details market-answer-data"><summary><span>Xem số liệu');
    expect(html.indexOf(narrative)).toBeLessThan(html.indexOf("Xem số liệu"));
    expect(html.indexOf("Xem số liệu")).toBeLessThan(html.indexOf("Cách tính và nguồn dữ liệu"));
    expect(html).not.toContain("Diễn giải tự động chưa hoàn tất");
    expect(html).not.toContain("Tóm tắt cũ");
  });

  it("honors a requested table over a general request to summarize a small result", () => {
    const query = priceComparison.market_query!;
    const market = { ...priceComparison, market_query: { ...query, rows: query.rows.slice(0, 1), row_count: 1,
      narrative: "FPT giảm 21,60% trong kỳ." } };
    const html = renderResult({ ...base, status: "success", sections: [market] }, true, false,
      "Tóm tắt giá đóng cửa FPT dưới dạng bảng");
    expect(html).toContain("<table");
    expect(html).not.toContain("Xem số liệu");
    expect(html).not.toContain("market-answer-narrative");
  });

  it("shows large results as a table unless the user asks for prose or rules out a table", () => {
    const query = priceComparison.market_query!;
    const market = { ...priceComparison, market_query: { ...query,
      rows: Array.from({ length: 6 }, (_, index) => ({ ...query.rows[0], ticker: `AA${index}` })),
      row_count: 6, narrative: "Có sáu mã trong danh sách." } };
    const result = { ...base, status: "success" as const, sections: [market] };
    expect(renderResult(result)).not.toContain("Xem số liệu");
    expect(renderResult(result, true, false, "Viết thành một đoạn dù số liệu có nhiều mã")).toContain("Xem số liệu");
    expect(renderResult(result, true, false, "Cho biết diễn biến, không cần trình bày dạng bảng")).toContain("Xem số liệu");
  });

  it.each([true, false])("leads a long series with its verified summary (%s current)", (current) => {
    const html = renderResult({ ...base, status: "success", sections: [dailySeries],
      synthesis: { answer: "Số liệu cũ liệt kê lại từng dòng.", source_refs: [] },
    }, current, false, "So sánh giá đóng cửa AAA và BBB trong tháng qua");
    expect(html).toContain('<div class="market-answer-narrative"><p>AAA tăng trong kỳ. BBB giảm.');
    expect(html).toContain('<details class="chat-trace-details market-answer-data"><summary><span>Xem số liệu theo phiên · 42 dòng');
    expect(html.match(/<tr>/g)).toHaveLength(43);
    expect(html).toContain("10.041");
    expect(html).not.toContain("Số liệu cũ liệt kê");
    expect(html).toContain("Cách tính và nguồn dữ liệu");
    expect(html).toContain("snapshot-prices");
  });

  it.each([
    "So sánh dưới dạng bảng giá đóng cửa",
    "Cho tôi giá đóng cửa từng phiên giao dịch",
  ])("keeps a long series visible when requested (%s)", (question) => {
    const html = renderResult({ ...base, status: "success", sections: [dailySeries] }, true, false, question);
    expect(html).not.toContain("Xem số liệu theo phiên");
    expect(html.match(/<tr>/g)).toHaveLength(43);
    expect(html).toContain("10.041");
  });

  it("keeps all series data visible when no verified summary exists", () => {
    const market = { ...dailySeries, market_query: { ...dailySeries.market_query!, narrative: undefined } };
    const html = renderResult({ ...base, status: "success", sections: [market],
      synthesis: { answer: "Số liệu cũ liệt kê lại từng dòng.", source_refs: [] },
    }, false, false, "So sánh giá đóng cửa AAA và BBB trong tháng qua");
    expect(html).not.toContain("Số liệu cũ liệt kê");
    expect(html).not.toContain("Xem số liệu theo phiên");
    expect(html.match(/<tr>/g)).toHaveLength(43);
    expect(html).toContain("Cách tính và nguồn dữ liệu");
  });

  it("uses the Market paragraph with the independent News caveat", () => {
    const market = { ...priceComparison, market_query: { ...priceComparison.market_query!,
      narrative: "Giá đóng cửa giảm trong giai đoạn được hỏi." } };
    const html = renderResult({ ...base, sections: [market, {
      task_id: "news-a", service: "news", status: "source_limited", answer: "Chưa tìm thấy bài phù hợp để giải thích diễn biến.",
      claims: [], warnings: [],
    }], synthesis: { answer: "Tóm tắt lặp số liệu và tin tức.", source_refs: [] } });
    expect(html).toContain("<p>Giá đóng cửa giảm trong giai đoạn được hỏi.</p>");
    expect(html).toContain("Chưa tìm thấy bài phù hợp");
    expect(html).not.toContain("Tóm tắt lặp số liệu");
  });

  it.each([true, false])("renders one compact comparison for current and saved turns (%s current)", (current) => {
    const html = renderResult({ ...base, status: "success", sections: [priceComparison],
      synthesis: { answer: "Tổng hợp lặp lại từng số và ngày", source_refs: ["E1"] } }, current);
    expect(html).toContain("FPT giảm mạnh hơn VCB");
    expect(html.match(/20\/10\/2026/g)).toHaveLength(1);
    expect(html.match(/20\/11\/2026/g)).toHaveLength(1);
    expect(html).toContain("57.400");
    expect(html).toContain("-21,60%");
    expect(html).toContain("-10,04%");
    expect(html).toContain('title="-21.60278745644599303100"');
    expect(html).not.toContain("Tổng hợp lặp lại từng số và ngày");
    expect(html).not.toContain("Tìm thấy 2 dòng dữ liệu thị trường");
    expect(html).toContain("Cách tính và nguồn dữ liệu");
    expect(html).toContain("snapshot-prices");
    expect(html).toContain("trace-a");
  });

  it("renders a session range percentage without a price change sign", () => {
    const html = renderResult({ ...base, status: "success", sections: [{
      task_id: "market-range", service: "market", status: "complete", answer: "Biên độ bình quân",
      claims: [], warnings: [], market_query: {
        columns: [{ name: "average_percent", description: "Biên độ bình quân", kind: "number", unit: "%" }],
        rows: [{ average_percent: "4.2875044754744" }], row_count: 1,
        interpretation: "", assumptions: [], verification: "scoped_session_range",
      },
    }] });
    expect(html).toContain(">4,29%</td>");
  });

  it("shows the checked takeaway with one set of figures and preserves detailed sources", () => {
    const section: QuerySection = { ...priceComparison, market_query: { ...priceComparison.market_query!,
      columns: [
        { name: "peak_day", description: "Ngày có mức giá đóng cửa cao nhất trong giai đoạn", kind: "date", unit: "ngày" },
        { name: "peak_price", description: "Mức giá đóng cửa cao nhất trong giai đoạn", kind: "number", unit: "đồng mỗi cổ phiếu" },
        { name: "down_pct", description: "Tỷ lệ phần trăm giá cuối kỳ thấp hơn đỉnh", kind: "number", unit: "%" },
      ], rows: [{ peak_day: "2026-11-16", peak_price: "21050", down_pct: "3.09" }], row_count: 1,
    } };
    const html = renderResult({ ...base, status: "success", sections: [section], synthesis: {
      answer: "Văn bản tổng hợp chứa các số và hậu tố nguồn lặp lại.",
      market_conclusion: "Giá cuối kỳ thấp hơn đỉnh.",
      source_refs: ["E1"],
    } });
    expect(html).toContain("Giá cuối kỳ thấp hơn đỉnh.");
    expect(html).toContain("Ngày đạt đỉnh");
    expect(html).toContain("16/11/2026");
    expect(html).toContain("21.050");
    expect(html).toContain(">3,09%</dd>");
    expect(html).not.toContain("+3,09%");
    expect(html).not.toContain("Văn bản tổng hợp chứa");
    expect(html).toContain("Cách tính và nguồn dữ liệu");
    expect(html).toContain("snapshot-prices");
  });

  it("keeps the cash difference when two tickers share the same sessions and price unit", () => {
    const query = priceComparison.market_query!;
    const section: QuerySection = { ...priceComparison, market_query: { ...query,
      columns: [...query.columns,
        { name: "delta", description: "Mức thay đổi giá bằng đồng", kind: "number", unit: "đồng" }],
      rows: query.rows.map((row, index) => ({ ...row, delta: index === 0 ? -12400 : -5600 })),
    } };
    const html = renderResult({ ...base, status: "success", sections: [section] });
    expect(html).toContain('class="market-answer-comparison"');
    expect(html.match(/20\/10\/2026/g)).toHaveLength(1);
    expect(html).toContain("Chênh lệch");
    expect(html).toContain(">-12.400</td>");
  });

  it("keeps unequal or missing trading periods visible without a comparison headline", () => {
    const original = priceComparison.market_query!;
    const rows = original.rows.map((row, index) => index === 1
      ? { ...row, start_date: "2026-10-21", percent_return: null } : row);
    const section = { ...priceComparison, market_query: { ...original, rows } };
    const html = renderResult({ ...base, sections: [section], synthesis: {
      answer: "Phần dữ liệu còn thiếu", source_refs: ["E1"],
    } });
    expect(html).not.toContain("giảm mạnh hơn");
    expect(html).toContain("Phần dữ liệu còn thiếu");
    expect(html).toContain("21/10/2026");
    expect(html).toContain("Dấu — cho biết cột chưa có dữ liệu.");
  });

  it("compacts Vietnamese column aliases and a shared currency in saved SQL results", () => {
    const original = priceComparison.market_query!;
    const aliases: Record<string, string> = {
      ticker: "ma_chung_khoan", start_date: "ngay_bat_dau", end_date: "ngay_ket_thuc",
      close_start: "gia_dau_ky", close_end: "gia_cuoi_ky", percent_return: "ty_suat_sinh_loi",
    };
    const columns = original.columns.map(column => ({ ...column,
      name: aliases[column.name] ?? column.name,
      unit: column.unit === "đồng mỗi cổ phiếu" ? "đồng trên một cổ phiếu" : column.unit,
    }));
    const rows = original.rows.map(row => ({ ...Object.fromEntries(Object.entries(row).map(
      ([key, value]) => [aliases[key] ?? key, value])), dong_tien: "VND" }));
    const section: QuerySection = { ...priceComparison, market_query: { ...original, rows, columns: [
      ...columns, { name: "dong_tien", description: "Đơn vị tiền tệ", kind: "text", unit: "không có" },
    ] } };
    const result = { ...base, sections: [section], synthesis: { answer: "Dữ liệu tổng hợp lặp", source_refs: [] } };
    const html = renderResult(result);
    expect(html).toContain("FPT giảm mạnh hơn VCB");
    expect(html).toContain("đồng/cổ phiếu");
    expect(html).not.toContain("Dữ liệu tổng hợp lặp");
    const differentCurrencies = rows.map((row, index) => index ? { ...row, dong_tien: "USD" } : row);
    const mixed = { ...section, market_query: { ...section.market_query!, rows: differentCurrencies } };
    expect(renderResult({ ...result, sections: [mixed] })).toContain("Dữ liệu tổng hợp lặp");
  });

  it("keeps the concise comparison when SQL supplies prices and returns without exact dates", () => {
    const query = priceComparison.market_query!;
    const columns = query.columns.filter(column => column.kind !== "date");
    const rows = query.rows.map(row => Object.fromEntries(columns.map(column => [column.name, row[column.name]])));
    const section = { ...priceComparison, market_query: { ...query, columns, rows } };
    const html = renderResult({ ...base, sections: [section] });
    expect(html).toContain("So sánh giá đóng cửa");
    expect(html).toContain("-21,60%");
    expect(html).not.toContain("20/10/2026");
    expect(html).not.toContain("20/11/2026");
  });

  it("keeps the two dates when they appear in the price column titles", () => {
    const query = priceComparison.market_query!;
    const columns = query.columns.filter(column => column.kind !== "date").map(column => {
      if (column.name === "close_start") return { ...column, description: "Giá đóng cửa ngày 20/10/2026" };
      if (column.name === "close_end") return { ...column, description: "Giá đóng cửa ngày 2026-11-20" };
      return column;
    });
    const section = { ...priceComparison, market_query: { ...query, columns } };
    const html = renderResult({ ...base, sections: [section] });
    expect(html).toContain(">20/10/2026</th>");
    expect(html).toContain(">20/11/2026</th>");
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
    expect(html).toContain("Cần kiểm tra lại");
    expect(html).not.toContain("Bản nháp");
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

  it("shows a single concise planner error when no source was queried", () => {
    const answer = "Chưa xác định được cách xử lý câu hỏi. Lượt này chưa truy vấn nguồn.";
    const html = renderResult({ ...base, answer, dataset_snapshot_id: "not_queried", warnings: ["ai_query_plan_invalid"] });
    expect(html.match(/Chưa xác định được cách xử lý câu hỏi\./g)).toHaveLength(1);
    expect(html).toContain("Bước phân tích chưa hợp lệ");
    expect(html).toContain('href="/evidence/trace-a"');
    expect(html).not.toContain("Chưa có nhận định đủ điều kiện");
    expect(html).not.toContain("Kết quả nghiên cứu");
  });

  it("keeps different news requests and their own source outcomes separate", () => {
    const html = renderResult({ ...base, dataset_snapshot_id: "news-aggregate", sections: [
      { task_id: "news-local", service: "news", title: "Tin lưu về HPG", status: "source_limited",
        source_status: "insufficient", dataset_snapshot_id: "news-saved", answer: "Kho đã kiểm không có tin phù hợp.",
        claims: [], warnings: [] },
      { task_id: "news-web", service: "news", title: "Tin trên web về FPT", status: "unavailable",
        source_status: "not_queried", reason: "domain_execution_error", answer: "Dịch vụ tìm tin tạm gián đoạn.",
        claims: [], warnings: [] },
    ] });
    expect(html).toContain('aria-label="Tin lưu về HPG"');
    expect(html).toContain('aria-label="Tin trên web về FPT"');
    expect(html).toContain("Chưa đủ nguồn");
    expect(html).toContain("Dịch vụ tạm gián đoạn");
    expect(html).toContain("<dd>Chưa truy vấn</dd>");
    expect(html).toContain("news-saved");
    expect(html).not.toContain("news-aggregate");
    expect(html).not.toContain("Hoàn tất một phần");
  });

  it("keeps the earlier Market result when report lookup has not started", () => {
    const html = renderResult({ ...base, sections: [
      { task_id: "market-a", service: "market", status: "complete", source_status: "verified",
        answer: "FPT tăng 4,11%.", claims: [], warnings: [] },
      { task_id: "financial-a", service: "financial", status: "unavailable", source_status: "not_queried",
        reason: "planning_incomplete", answer: "Phần Báo cáo tài chính chưa được truy vấn trong lượt này.",
        claims: [], warnings: [] },
    ] });
    expect(html).toContain("FPT tăng 4,11%.");
    expect(html).toContain("Chưa truy vấn</p>");
    expect(html).not.toContain("Dịch vụ tạm gián đoạn");
  });

  it("renders weekly News separately when older events lack current evidence", () => {
    const html = renderResult({ ...base, sections: [
      { task_id: "news_current", service: "news", title: "Tin trong kỳ", status: "complete",
        source_status: "verified", answer: "FPT công bố tin mới trong tuần.",
        claims: [], warnings: [], dataset_snapshot_id: "weekly-saved" },
      { task_id: "news_prior", service: "news", title: "Sự kiện cũ còn ảnh hưởng", status: "source_limited",
        source_status: "insufficient", answer: "Đã kiểm kho tin và chưa đủ căn cứ về ảnh hưởng hiện tại.",
        claims: [], warnings: [], dataset_snapshot_id: "prior-saved" },
    ] });
    expect(html).toContain('aria-label="Tin trong kỳ"');
    expect(html).toContain('aria-label="Sự kiện cũ còn ảnh hưởng"');
    expect(html).toContain("FPT công bố tin mới trong tuần.");
    expect(html).toContain("Chưa đủ nguồn");
    expect(html).toContain("weekly-saved");
    expect(html).toContain("prior-saved");
    expect(html).not.toContain("Chưa truy vấn");
  });

  it("keeps checked financial rows once when a separate calculation lacks its inputs", () => {
    const source = { ...worker, answer: "Lãi sau thuế riêng quý III là 7.546.104.911 đồng." };
    const reason = "Bước lập phép tính chưa xác định được thứ tự các toán hạng.";
    const problem: QuerySection = {
      task_id: "calculation", service: "financial", status: "review_required", answer: reason,
      claims: [], warnings: ["financial_calculation_plan_incomplete"],
    };
    const html = renderResult({ ...base, synthesis: { answer: "7.546.104.911 đồng thuộc quý III.", source_refs: ["s"] }, sections: [
      problem,
      { ...problem, task_id: "dependency", status: "source_limited", reason: "dependency_not_complete", answer: "Thiếu kết quả từ bước trước." },
      { ...problem, task_id: "lookup", status: "partial", answer: source.answer, warnings: [], source_turns: [source] },
    ] });
    expect(html.match(/7\.546\.104\.911 đồng/g)).toHaveLength(1);
    expect(html.match(new RegExp(reason, "g"))).toHaveLength(1);
    expect(html).not.toContain('aria-label="Tổng hợp"');
    expect(html).not.toContain("Thiếu kết quả từ bước trước");
    expect(html).not.toContain("Chưa có nhận định đủ điều kiện");
    expect(html).toContain("Mở nguồn PDF");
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
    { formula: "sum_minus", count: 3, factor: undefined, verified: true },
    { formula: "sum_minus", count: 2, factor: undefined, verified: false },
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

  it.each(["ai", "fallback"] as const)("leads with the %s conclusion and shows two distinct FPT PDF inputs once", (mode) => {
    const consolidated: FinancialReportTurn = {
      ...worker, document_id: "fpt-consolidated", turn_id: "consolidated-worker", report_title: "FPT hợp nhất quý III/2026",
      answer: "Tiền và tương đương tiền hợp nhất là 7.377.342.139.505 đồng.",
      citations: [{ source_id: "consolidated-cash", page: 3, quote: "7.377.342.139.505", row: 9, col: 4 }],
    };
    const separate: FinancialReportTurn = {
      ...worker, document_id: "fpt-separate", turn_id: "separate-worker", report_title: "FPT riêng quý III/2026",
      answer: "Tiền và tương đương tiền của công ty mẹ là 2.361.827.774.100 đồng.",
      citations: [{ source_id: "separate-cash", page: 3, quote: "2.361.827.774.100", row: 9, col: 4 }],
    };
    const sourceIds = ["consolidated-cash", "separate-cash"];
    const proofs = sourceIds.map((source_id) => ({ kind: "pinned_exact_cell", source_id }));
    const lookup: QuerySection = {
      task_id: "cash-consolidated", service: "financial", status: "complete", answer: consolidated.answer,
      claims: [], warnings: [], source_turns: [consolidated],
    };
    const calculation: QuerySection = {
      ...lookup, task_id: "cash-ratio", answer: ["Kết quả tính 3,1236 lần.", consolidated.answer, separate.answer].join("\n\n"),
      source_turns: [consolidated, separate], verified_numerics: proofs,
      publication_validation: { valid: true, source_ids: sourceIds },
      calculation: { formula: "expression", value: "3.1236", operand_proofs: proofs },
    };
    const result: QueryResponse = { ...base,
      financial_summary: { answer: "Tiền và tương đương tiền hợp nhất **gấp 3,1236 lần** công ty mẹ.", mode, elapsed_ms: 654 },
      sections: [
        lookup,
        { ...lookup, task_id: "cash-separate", answer: separate.answer, source_turns: [separate] },
        calculation,
        { task_id: "news-a", service: "news", status: "source_limited", answer: "Tin tức mới chưa đủ nguồn.", claims: [], warnings: [] },
      ],
    };
    const html = renderResult(result, mode === "ai");
    expect(html).toContain("<strong>gấp 3,1236 lần</strong>");
    expect(html).not.toContain('aria-label="Kết luận báo cáo tài chính"');
    expect(html.indexOf('aria-label="Kết quả báo cáo tài chính"')).toBeLessThan(html.indexOf("3,1236 lần"));
    expect(html.indexOf("3,1236 lần")).toBeLessThan(html.indexOf("7.377.342.139.505 đồng"));
    expect(html.match(/3,1236 lần/g)).toHaveLength(1);
    expect(html.match(/7\.377\.342\.139\.505 đồng/g)).toHaveLength(1);
    expect(html.match(/2\.361\.827\.774\.100 đồng/g)).toHaveLength(1);
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(2);
    expect(html.match(/Đã đối chiếu nguồn PDF/g)).toHaveLength(1);
    expect(html).toContain("FPT hợp nhất quý III/2026");
    expect(html).toContain("FPT riêng quý III/2026");
    expect(html).toContain("Tin tức mới chưa đủ nguồn.");

    const legacy = renderResult({ ...result, financial_summary: undefined });
    expect(legacy).toContain("Kết quả tính 3,1236 lần.");
    expect(legacy.match(/Mở nguồn PDF/g)).toHaveLength(2);

    const targetedSummary = renderResult({ ...result,
      financial_summary: { ...result.financial_summary!, task_ids: ["cash-ratio"] },
      sections: [...result.sections!, { ...calculation, task_id: "cash-difference", answer: "Hai số chênh 5.015.514.365.405 đồng." }],
    });
    expect(targetedSummary).toContain("<strong>gấp 3,1236 lần</strong>");
    expect(targetedSummary).not.toContain("Kết quả tính 3,1236 lần.");
    expect(targetedSummary).toContain("Hai số chênh 5.015.514.365.405 đồng.");

    const unverified = renderResult({ ...result, sections: [lookup, {
      ...calculation, publication_validation: { valid: true, source_ids: [sourceIds[0]!, "wrong-cash"] },
    }] });
    expect(unverified).not.toContain("<strong>gấp 3,1236 lần</strong>");
    expect(unverified).toContain("Chưa xác nhận kết quả tính");
    expect(unverified.match(/Mở nguồn PDF/g)).toHaveLength(2);
  });

  it("does not repeat verified operands already printed in the conclusion and keeps their PDF controls", () => {
    const inputs = [
      { label: "Doanh thu thuần", source_id: "revenue", value: "177661419641", amount: "177.661.419.641 đồng" },
      { label: "Giá vốn", source_id: "cost", value: "126525372761", amount: "126.525.372.761 đồng" },
    ];
    const sources = inputs.map(({ label, source_id, amount }, index) => ({
      ...worker, turn_id: source_id, answer: `${label} là ${amount}.`,
      citations: [{ source_id, page: 9, row: index + 4, col: 4, quote: amount }],
      publication_validation: { valid: true, source_id },
    }));
    const proofs = inputs.map(({ amount: _amount, ...input }) => ({ ...input, unit: "vnd", document_id: "report-a", kind: "pinned_exact_cell" }));
    const paragraph = "Biên lãi gộp là 28,78%.";
    const html = renderResult({ ...base, status: "success", financial_summary: {
      answer: `${paragraph}\n\nDoanh thu thuần ${inputs[0]!.amount}, giá vốn ${inputs[1]!.amount}.`,
      mode: "fallback", elapsed_ms: 1, task_ids: ["calculation"],
    }, sections: [{
      task_id: "calculation", service: "financial", status: "complete", answer: paragraph,
      claims: [], warnings: [], source_turns: sources, verified_numerics: proofs,
      publication_validation: { valid: true, source_ids: inputs.map((input) => input.source_id) },
      calculation: { formula: "expression", value: "28.78", operand_proofs: proofs },
    }] });
    expect(html.match(/177\.661\.419\.641 đồng/g)).toHaveLength(1);
    expect(html.match(/126\.525\.372\.761 đồng/g)).toHaveLength(1);
    expect(html).toContain("Mở nguồn PDF · Doanh thu thuần · Trang 9 · Cột 4");
    expect(html).toContain("Mở nguồn PDF · Giá vốn · Trang 9 · Cột 4");
  });

  it.each([true, false])("shows a same-period comparison once with both source links (%s verified)", (verified) => {
    const current = { ...worker, answer: "Sáu tháng đầu 2025 là 12.511.958 triệu đồng.\nĐối chiếu ở cột 3." };
    const prior = { ...worker, turn_id: "prior-turn", answer: "Cùng kỳ 2024 là 13.422.487 triệu đồng.\nĐối chiếu ở cột 4.",
      citations: [{ source_id: "prior-cell", quote: "13.422.487", page: 12, col: 4 }] };
    const conclusion = "Giảm 910.529 triệu đồng so với cùng kỳ. Tỷ lệ thay đổi: -6,78%.";
    const html = renderResult({ ...base, sections: [{
      task_id: "comparison", service: "financial", status: "complete", claims: [], warnings: [],
      answer: [conclusion, current.answer, prior.answer].join("\n"), source_turns: [current, prior],
      verified_numerics: [
        { kind: "pinned_exact_cell", source_id: "original-source" },
        { kind: "registered_source_cell", source_id: "prior-cell" },
      ],
      publication_validation: { valid: true, source_ids: ["original-source", verified ? "prior-cell" : "other-cell"] },
    }] });
    expect(html.match(/12\.511\.958 triệu đồng/g)).toHaveLength(1);
    expect(html.match(/13\.422\.487 triệu đồng/g)).toHaveLength(1);
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(2);
    expect(html).toContain(conclusion);
    expect(html.includes("Đã đối chiếu nguồn PDF")).toBe(verified);
    expect(html.includes("Cần kiểm tra lại")).toBe(!verified);
  });

  it("keeps independent calculations with their own sources when the summary spans reports", () => {
    const reports = [worker, { ...worker, document_id: "report-b", turn_id: "worker-b", report_title: "Báo cáo B" }];
    const sections: QuerySection[] = reports.map((report, index) => ({
      task_id: `calculation-${index}`, service: "financial", status: "complete", claims: [], warnings: [],
      answer: `Kết quả phép tính ${index + 1}.`, financial: report,
      calculation: { formula: "multiply", factor: "2", operand_proofs: [{ kind: "pinned_exact_cell" }] },
    }));
    const html = renderResult({ ...base, sections, financial_summary: {
      answer: "Tổng hợp chung hai báo cáo.", mode: "ai", elapsed_ms: 200,
      task_ids: sections.map((section) => section.task_id),
    } });
    const cards = html.split('aria-label="Kết quả báo cáo tài chính"').slice(1);
    expect(cards).toHaveLength(2);
    expect(cards[0]).toMatch(/Kết quả phép tính 1\..*Mở nguồn PDF/s);
    expect(cards[1]).toMatch(/Kết quả phép tính 2\..*Mở nguồn PDF/s);
    expect(html).not.toContain("Tổng hợp chung hai báo cáo.");
  });

  it("uses the visible certified cells for a side-by-side list of figures", () => {
    const other = { ...worker, turn_id: "other-turn", answer: "Số còn lại 90 đồng.",
      citations: [{ source_id: "second-cell", page: 12, quote: "90", col: 4 }] };
    const html = renderResult({ ...base, query_plan: { tasks: [{
      task_id: "compare", operation: "compare", parameters: { comparison: "side_by_side" },
    }] }, sections: [{
      task_id: "compare", service: "financial", status: "complete", claims: [], warnings: [],
      answer: "Số thứ nhất: 120 vnd. Số thứ hai: 90 vnd.", source_turns: [worker, other],
      verified_numerics: [
        { kind: "pinned_exact_cell", source_id: "original-source" },
        { kind: "registered_source_cell", source_id: "second-cell" },
      ],
      publication_validation: { valid: true, source_ids: ["original-source", "second-cell"] },
    }] });
    expect(html).toContain(other.answer);
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(2);
    expect(html).not.toContain("120 vnd");
  });

  it.each([true, false])("labels a single PDF lookup by its certified cell (%s verified)", (verified) => {
    const financial: FinancialReportTurn = {
      ...worker, answer: "Số cuối kỳ là 120 đồng.",
      publication_validation: { valid: true, source_id: verified ? "original-source" : "different-source" },
    };
    const html = renderResult({ ...base, sections: [{
      task_id: "lookup", service: "financial", status: "complete", claims: [], warnings: [],
      answer: financial.answer, financial,
      verified_numeric: { kind: "pinned_exact_cell", source_id: "original-source" },
    }] });
    expect(html.match(/120 đồng/g)).toHaveLength(1);
    expect(html).toContain("Mở nguồn PDF");
    expect(html.includes("Đã đối chiếu nguồn PDF")).toBe(verified);
    expect(html.includes("Cần kiểm tra lại")).toBe(!verified);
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

  it("keeps a specific missing-evidence reason as the only explanation without sources", () => {
    const html = renderResult({ ...base, sections: [{
      task_id: "missing-cell", service: "financial", status: "source_limited",
      answer: "Chưa xác minh được đơn vị của ô nguồn ngày 30/06/2025.",
      claims: [], warnings: [], financial_stop: "insufficient_evidence",
    }] });
    expect(html).toContain("Chưa xác minh được đơn vị của ô nguồn ngày 30/06/2025.");
    expect(html).not.toContain("Chưa đủ căn cứ trong báo cáo");
    expect(html).not.toContain("Kết quả nghiên cứu");
  });

  it("keeps a failed calculation's specific reason with its two verified PDF inputs", () => {
    const second = { ...worker, turn_id: "denominator", answer: "Tổng nợ là 200 đồng." };
    const reason = "Chưa xác minh được công thức của phép tính.";
    const html = renderResult({ ...base, query_plan: { tasks: [
      { task_id: "ratio", operation: "calculate", depends_on: ["part", "whole"] },
    ] }, sections: [
      { task_id: "part", service: "financial", status: "complete", answer: worker.answer, claims: [], warnings: [], financial: worker },
      { task_id: "whole", service: "financial", status: "complete", answer: second.answer, claims: [], warnings: [], financial: second },
      { task_id: "ratio", service: "financial", status: "review_required", answer: reason, claims: [], warnings: [] },
    ] });
    expect(html.match(/Kết quả báo cáo tài chính/g)).toHaveLength(1);
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(2);
    expect(html.indexOf(reason)).toBeLessThan(html.indexOf("Mở nguồn PDF"));
    expect(html).not.toContain("Kết quả nghiên cứu");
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
    const html = renderResult({ ...base, sections: [missing, { ...missing, task_id: "same-report-missing" }] });
    expect(html.match(/Kho chưa có BCTC hợp nhất TCB năm 2035\./g)).toHaveLength(1);
    expect(html.match(/Xem BCTC hợp nhất TCB năm 2025 \(31\/12\/2025\)/g)).toHaveLength(1);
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
    expect(html).toContain("Chưa xác nhận nguyên nhân tăng.");
    expect(html).not.toContain("Chưa đủ căn cứ trong báo cáo");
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

  it("shows all narrative paragraphs above their numbered PDF sources, even across tasks", () => {
    const first: FinancialReportTurn = {
      ...worker, answer: "Tài sản dùng tỷ giá cuối kỳ.\n\nDoanh thu dùng tỷ giá ngày giao dịch.",
      citations: [
        { source_id: "assets", page: 15, quote: "Tài sản quy đổi theo tỷ giá cuối kỳ." },
        { source_id: "revenue", page: 16, quote: "Tỷ giá ngày giao dịch áp dụng cho doanh thu." },
      ],
      request_context: { answer_path: "verified_passage_synthesis", summary_point_sources: [["assets"], ["revenue"]] },
    };
    const second: FinancialReportTurn = {
      ...worker, turn_id: "fx-equity", answer: "Chênh lệch tỷ giá ghi trong vốn chủ sở hữu.",
      citations: [{ source_id: "equity", page: 16, quote: "Ghi trong vốn chủ sở hữu." }],
    };
    const html = renderResult({ ...base, sections: [first, second].map((financial) => ({
      service: "financial", task_id: financial.turn_id, status: "complete", answer: financial.answer,
      financial, warnings: [], claims: [],
    })) });
    expect(html).toMatch(/Tài sản dùng tỷ giá cuối kỳ\.<sup[^>]*> \[1\]/);
    expect(html).toMatch(/Doanh thu dùng tỷ giá ngày giao dịch\.<sup[^>]*> \[2\]/);
    expect(html).toMatch(/Chênh lệch tỷ giá ghi trong vốn chủ sở hữu\.<sup[^>]*> \[3\]/);
    expect(html.indexOf(second.answer)).toBeLessThan(html.indexOf("Nguồn đối chiếu từ PDF"));
    expect(html.indexOf(second.answer)).toBeLessThan(html.indexOf("Mở nguồn PDF"));
    expect(html).toContain("Trang 16 · 2 đoạn trích");
    expect(html.match(/Mở nguồn PDF/g)).toHaveLength(3);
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


describe("conceptual branch rendering", () => {
  it("describes a failed Market task without news publication evidence", () => {
    const html = renderResult({ ...base, status: "partial", sections: [
      { task_id: "market", service: "market", status: "review_required",
        answer: "Chưa xác minh được truy vấn.", claims: [], warnings: [] },
    ] });
    expect(html).toContain("Chưa có kết quả thị trường đã xác minh");
    expect(html).not.toContain("Bằng chứng giữ ngày công bố");
    expect(html).not.toContain("Chưa có nhận định đủ điều kiện");
  });
  it("does not describe a general explanation as missing news evidence", () => {
    const html = renderResult({ ...base, status: "success",
      synthesis: { answer: "Giải thích chung: SMA là trung bình giá.", source_refs: ["E1"] },
      sections: [{ task_id: "concept", service: "general", status: "complete",
        answer: "SMA là trung bình giá đóng cửa trong số phiên đã chọn.", claims: [], warnings: [] }],
    });
    expect(html).toContain("Nội dung từ tác nhân giải thích");
    expect(html).toContain("không phải số liệu thị trường đã truy vấn");
    expect(html).not.toContain("Chưa có nhận định đủ điều kiện");
    expect(html).not.toContain("Bằng chứng giữ ngày công bố");
  });
});
