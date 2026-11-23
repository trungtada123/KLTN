import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { apiBase } from "../../src/api/apiBase";
import { FinancialReportsError, financialReportsApi, type FinancialReportTurn } from "../../src/api/financialReportsApi";
import { queryApi } from "../../src/api/queryApi";
import { FinancialReportAnswer, FinancialReportResult, FinancialSourcePage, financialSourceErrorMessage } from "../../src/features/chat/FinancialReportChat";
import { groupReadyReports } from "../../src/features/chat/FinancialReportCatalog";

afterEach(() => vi.unstubAllGlobals());

const TURN: FinancialReportTurn = {
  turn_id: "turn-1", document_id: "hpg_dev3", status: "draft", revision: 2,
  answer: "210.890.145.821 VND <img src=x onerror=alert(1)>", options: [], citations: [],
};

describe("financial report chat", () => {
  it("finds ready reports by ticker and accent-insensitive company name", () => {
    const ready = { ticker: "TCB", company_name: "Ngân hàng Kỹ Thương Việt Nam",
      sha256: "sha", title: "TCB · Báo cáo tài chính", period: "Quý II/2025",
      provenance: "cafef", status: "ready", catalog_scope: "consolidated" } as const;
    const documents = [
      { ...ready, document_id: "tcb-old", period_end: "2025-03-31" },
      { ...ready, document_id: "tcb-current", period_end: "2025-06-30" },
      { ...ready, document_id: null, status: "pending_parse" as const },
      { ...ready, document_id: "hpg-current", ticker: "HPG", company_name: "Hòa Phát", title: "BCTC HPG" },
    ];
    const tcbReports = groupReadyReports(documents, "ngan hang ky thuong");
    expect(tcbReports).toHaveLength(1);
    expect(tcbReports[0]?.reports.map((report) => report.document_id)).toEqual(["tcb-current", "tcb-old"]);
    expect(groupReadyReports(documents, "hpg").map((group) => group.ticker)).toEqual(["HPG"]);
    expect(groupReadyReports(documents, "pms")).toEqual([]);
  });

  it("hides confirmed predecessor PDFs while retaining current and older unversioned editions", () => {
    const report = { ticker: "FPT", company_name: "FPT", sha256: "sha",
      title: "FPT · Báo cáo riêng 6 tháng 2026", period: "6 tháng 2026",
      provenance: "cafef", status: "ready" } as const;
    const groups = groupReadyReports([
      { ...report, document_id: "replaced-pdf", catalog_current: false },
      { ...report, document_id: "corrected-pdf", catalog_current: true },
      { ...report, document_id: "older-edition", period: "6 tháng 2025" },
    ], "FPT");
    expect(groups[0]?.reports.map((item) => item.document_id)).toEqual(["corrected-pdf", "older-edition"]);
  });

  it("sends the selected report id beside the original question", async () => {
    const capability = "owned_report_capability_for_testing_0123456789";
    vi.stubGlobal("localStorage", { getItem: () => capability });
    const response = { trace_id: "trace-report", status: "success", answer: "Tổng tài sản", claims: [], warnings: [], dataset_snapshot_id: "" };
    const fetchMock = vi.fn().mockResolvedValue(new Response(`event: result\ndata: ${JSON.stringify(response)}\n\n`));
    vi.stubGlobal("fetch", fetchMock);

    await queryApi.askStream("Tổng tài sản cuối kỳ?", undefined, {
      conversationId: "conversation-a", clientTurnId: "new-turn", financialDocumentId: "tcb_approved_report",
    });

    const request = JSON.parse(fetchMock.mock.calls[0]?.[1]?.body as string);
    expect(request).toMatchObject({ question: "Tổng tài sản cuối kỳ?", context: { document_id: "tcb_approved_report" } });
    expect(fetchMock.mock.calls[0]?.[1]?.headers["X-Conversation-Key"]).toBe(capability);
  });

  it("shows options and a typed reply form only on the pending turn", () => {
    const clarification: FinancialReportTurn = {
      ...TURN, status: "clarify", answer: "Bạn muốn hỏi về công ty nào?", options: [{ id: "opt-1", label: "HPG" }],
    };
    const pending = renderToStaticMarkup(<FinancialReportResult result={clarification} conversationId="conversation-1" pending onReply={() => undefined} />);
    expect(pending).toContain("Lựa chọn làm rõ");
    expect(pending).toContain(">HPG</button>");
    expect(pending).toContain('<form class="financial-clarification">');
    expect(pending).toContain("Thông tin làm rõ");
    expect(pending).toContain('enterKeyHint="send"');
    expect(pending).toContain("Gửi làm rõ");
    const withoutOptions = renderToStaticMarkup(<FinancialReportResult result={{ ...clarification, options: [] }} conversationId="conversation-1" pending onReply={() => undefined} />);
    expect(withoutOptions).toContain("Gửi làm rõ");
    expect(withoutOptions).not.toContain("Lựa chọn làm rõ");
    const history = renderToStaticMarkup(<FinancialReportResult result={clarification} conversationId="conversation-1" onReply={() => undefined} />);
    expect(history).toContain(clarification.answer);
    expect(history).not.toContain("Lựa chọn làm rõ");
    expect(history).not.toContain("Gửi làm rõ");
  });

  it("labels an answer awaiting review and renders its content as text", () => {
    const html = renderToStaticMarkup(<FinancialReportAnswer result={TURN} />);
    expect(html).toContain("Cần kiểm tra lại");
    expect(html).not.toContain("Bản nháp");
    expect(html).toContain("210.890.145.821 VND");
    expect(html).toContain("&lt;img");
    expect(html).not.toContain("<img");
  });

  it("labels a supported partial answer separately from missing evidence and service errors", () => {
    const html = renderToStaticMarkup(<FinancialReportResult result={{
      ...TURN, status: "partial", answer: "Tổng tài sản có nguồn. Chưa xác minh số nhân viên.",
      coverage: { verified_parts: 1, unverified_requested_parts: ["Số nhân viên"] },
      citations: [{ source_id: "cell", quote: "17.333", page: 9 }],
    }} conversationId="conversation-1" onReply={() => undefined} />);
    expect(html).toContain("Cần kiểm tra lại");
    expect(html).toContain("Mở nguồn PDF");
    expect(html).not.toContain("Chưa đủ bằng chứng");
    expect(html).not.toContain("Tạm thời chưa xử lý được");
  });

  it("lists each narrative source once and keeps separate table cells directly accessible", () => {
    const first = { source_id: "first", page: 12, quote: "Tỷ giá mua", claim_text: "Tài sản" };
    const second = { source_id: "second", page: 12, quote: "Tỷ giá bán", claim_text: "Nợ" };
    const html = renderToStaticMarkup(<FinancialReportResult result={{
      ...TURN,
      citations: [
        first, second, { ...first, claim_text: "Tiền gửi" }, { ...second, claim_text: "Nợ khác" },
        { source_id: "cell", page: 12, quote: "120", table_id: "table-1", row: 2, col: 3 },
        { source_id: "next", page: 13, quote: "Tỷ giá bình quân" },
      ],
    }} conversationId="conversation-1" onReply={() => undefined} />);
    expect(html).toContain("<summary>Trang 12 · 2 đoạn trích</summary>");
    expect(html.match(/Mở nguồn PDF · Đoạn/g)).toHaveLength(2);
    expect(html).toContain("Mở nguồn PDF · Trang 12 · Cột 3");
    expect(html).toContain("Mở nguồn PDF · Trang 13");
  });

  it("shows the verified number when AI did not finish writing the answer", () => {
    const partial: FinancialReportTurn = {
      ...TURN, status: "partial",
      answer: "Gemini chưa diễn giải được. Bạn có thể mở ô PDF.",
      ai_processing: { interpretation: "gemini", answer: null },
      citations: [{ source_id: "cell-afs", quote: "145.942.288", page: 11, row: 18, col: 2 }],
      verified_fact: {
        source_id: "cell-afs", company: "TCB", metric: "Chứng khoán đầu tư sẵn sàng để bán",
        date: "31/12/2025", amount: "145.942.288", unit: "triệu đồng", scope: "hợp nhất",
        statement: "Báo cáo tình hình tài chính hợp nhất",
      },
    };
    const html = renderToStaticMarkup(<FinancialReportResult result={partial}
      conversationId="conversation-1" onReply={() => undefined} />);
    expect(html).toContain("AI chưa diễn giải được.");
    expect(html).not.toContain("Gemini");
    expect(html).toContain('aria-label="Số liệu đã đối chiếu với PDF"');
    expect(html).toContain("145.942.288 triệu đồng");
    expect(html).toContain("TCB · hợp nhất · 31/12/2025");
    expect(html).toContain("Mở nguồn PDF · Chứng khoán đầu tư sẵn sàng để bán · Trang 11 · Cột 2");
    expect(html).not.toContain("Dòng 18");
    const missingCitation = renderToStaticMarkup(<FinancialReportResult result={{ ...partial, citations: [] }}
      conversationId="conversation-1" onReply={() => undefined} />);
    expect(missingCitation).not.toContain("145.942.288 triệu đồng");
  });

  it("renders separate evidence and context boxes over the exact page and discards invalid coordinates", () => {
    const png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==";
    const html = renderToStaticMarkup(<FinancialSourcePage source={{
      page: 7, png_base64: png,
      boxes: [{ x: 0.1, y: 0.2, w: 0.3, h: 0.4 }, { x: 0.9, y: 0.9, w: 0.3, h: 0.4 }],
      context_boxes: [{ x: 0.05, y: 0.1, w: 0.9, h: 0.8 }],
    }} />);
    expect(html).toContain("Trang 7 của báo cáo tài chính");
    expect(html).toContain('class="financial-source-evidence" x="0.1" y="0.2" width="0.3" height="0.4"');
    expect(html).toContain('class="financial-source-context" x="0.05"');
    expect(html.match(/<rect/g)).toHaveLength(2);
    expect(renderToStaticMarkup(<FinancialSourcePage source={{ page: 7, png_base64: png, boxes: [], context_boxes: [] }} />)).toContain("chưa có vùng trích dẫn chính xác");
  });

  it("uses the conversation capability for every request and sends one clarification value with the revision", async () => {
    const capability = "capability_for_financial_report_testing_012345";
    vi.stubGlobal("localStorage", { getItem: () => capability });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ enabled: false, documents: [] }))
      .mockResolvedValueOnce(Response.json(TURN))
      .mockResolvedValueOnce(Response.json(TURN))
      .mockResolvedValueOnce(Response.json(TURN))
      .mockResolvedValueOnce(Response.json({ page: 7, boxes: [], context_boxes: [], png_base64: null }))
      .mockResolvedValueOnce(new Response("%PDF-1.7", { headers: { "Content-Type": "application/pdf" } }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(financialReportsApi.catalog()).resolves.toEqual({ enabled: false, documents: [] });
    await financialReportsApi.ask("Câu hỏi nối tiếp", "turn-0");
    await financialReportsApi.clarify("turn-1", 2, { option_id: "opt-1" });
    await financialReportsApi.clarify("turn-1", 3, { text: "Công ty mẹ" });
    await financialReportsApi.source("turn-1", "source/7");
    await expect(financialReportsApi.pdf("turn-1")).resolves.toBeInstanceOf(Blob);

    expect(fetchMock.mock.calls.every(([, init]) => init.headers["X-Conversation-Key"] === capability)).toBe(true);
    expect(JSON.parse(fetchMock.mock.calls[1]?.[1].body)).toEqual({ question: "Câu hỏi nối tiếp", previous_turn_id: "turn-0" });
    expect(JSON.parse(fetchMock.mock.calls[2]?.[1].body)).toEqual({ revision: 2, option_id: "opt-1" });
    expect(JSON.parse(fetchMock.mock.calls[3]?.[1].body)).toEqual({ revision: 3, text: "Công ty mẹ" });
    expect(fetchMock.mock.calls[4]?.[0]).toBe(`${apiBase}/financial-reports/questions/turn-1/sources/source%2F7`);
    expect(fetchMock.mock.calls[5]?.[0]).toBe(`${apiBase}/financial-reports/questions/turn-1/pdf`);
  });

  it("scopes unified chat sources to the saved conversation and exact report revision", async () => {
    const capability = "capability_for_financial_report_testing_012345";
    vi.stubGlobal("localStorage", { getItem: () => capability });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ page: 7, boxes: [], context_boxes: [], png_base64: null }))
      .mockResolvedValueOnce(new Response("%PDF-1.7", { headers: { "Content-Type": "application/pdf" } }));
    vi.stubGlobal("fetch", fetchMock);
    const context = { conversationId: "conversation-1", revision: TURN.revision };

    await financialReportsApi.source(TURN.turn_id, "source/7", undefined, context);
    await financialReportsApi.pdf(TURN.turn_id, undefined, context);

    expect(fetchMock.mock.calls.every(([, init]) => init.headers["X-Conversation-Key"] === capability)).toBe(true);
    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${apiBase}/financial-reports/questions/turn-1/sources/source%2F7?conversation_id=conversation-1&revision=2`);
    expect(fetchMock.mock.calls[1]?.[0]).toBe(`${apiBase}/financial-reports/questions/turn-1/pdf?conversation_id=conversation-1&revision=2`);
  });

  it("gives an explicit reopening instruction for stale or inaccessible saved source links", () => {
    const missingTurn = new FinancialReportsError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND");
    expect(financialSourceErrorMessage(missingTurn, "preview")).toContain("Gửi lại câu hỏi để mở nguồn mới");
    expect(financialSourceErrorMessage(new FinancialReportsError(410), "pdf")).toContain("hết hạn");
    expect(financialSourceErrorMessage(new FinancialReportsError(503), "pdf")).toBe("Chưa mở được bản PDF đầy đủ.");
  });

  it("distinguishes a selected option, typed reply, and new question over the normal query stream", async () => {
    const capability = "capability_for_financial_report_testing_012345";
    vi.stubGlobal("localStorage", { getItem: () => capability });
    const result = { status: "success", answer: TURN.answer, claims: [], warnings: [], financial: TURN };
    const sse = () => new Response(`event: result\ndata: ${JSON.stringify(result)}\n\n`, { headers: { "Content-Type": "text/event-stream" } });
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(sse()));
    vi.stubGlobal("fetch", fetchMock);

    const context = { conversationId: "conversation-1", clientTurnId: "chat-turn-2" };
    const turn = { turn_id: "turn-1", revision: 1 };
    const selected = { ...turn, option_id: "opt-1" };
    await expect(queryApi.askStream("HPG", undefined, { ...context, financialFollowup: selected })).resolves.toMatchObject(result);
    await queryApi.askStream("Ý tôi là HPG", undefined, { ...context, financialFollowup: turn });
    await queryApi.askStream("Giá HPG hôm nay?", undefined, { ...context, financialNewQuestion: true });
    await queryApi.askStream("Yêu cầu từ client cũ", undefined, context);

    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${apiBase}/query/stream`);
    expect(fetchMock.mock.calls[0]?.[1].headers["X-Conversation-Key"]).toBe(capability);
    expect(JSON.parse(fetchMock.mock.calls[0]?.[1].body)).toMatchObject({ question: "HPG", conversation_id: "conversation-1", options: { financial_followup: selected } });
    const typed = JSON.parse(fetchMock.mock.calls[1]?.[1].body);
    expect(typed).toMatchObject({ question: "Ý tôi là HPG", conversation_id: "conversation-1" });
    expect(typed.options.financial_followup).toEqual(turn);
    expect(typed.options).not.toHaveProperty("financial_new_question");
    const newQuestion = JSON.parse(fetchMock.mock.calls[2]?.[1].body);
    expect(newQuestion).toMatchObject({ question: "Giá HPG hôm nay?", options: { financial_new_question: true } });
    expect(newQuestion.options).not.toHaveProperty("financial_followup");
    expect(JSON.parse(fetchMock.mock.calls[3]?.[1].body).options).not.toHaveProperty("financial_new_question");
  });

  it("keeps an unbound clarification and replies to that turn before continuing with a bound report", async () => {
    vi.stubGlobal("localStorage", { getItem: () => "capability_for_financial_report_testing_012345" });
    const clarification: FinancialReportTurn = {
      turn_id: "turn-1", document_id: null, revision: 1, status: "clarify", clarification_kind: "report_selection",
      answer: "Bạn muốn xem tổng tài sản của công ty nào?", options: [], citations: [],
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json(clarification))
      .mockResolvedValueOnce(Response.json(TURN))
      .mockResolvedValueOnce(Response.json({ ...TURN, turn_id: "turn-2" }));
    vi.stubGlobal("fetch", fetchMock);

    const pending = await financialReportsApi.ask("Tổng tài sản là bao nhiêu?");
    expect(pending).toEqual(clarification);
    expect(renderToStaticMarkup(<FinancialReportAnswer result={pending} />)).toContain(clarification.answer);
    const resolved = await financialReportsApi.clarify(pending.turn_id, pending.revision, { text: "Hòa Phát" });
    expect(resolved).toMatchObject({ turn_id: pending.turn_id, document_id: "hpg_dev3", status: "draft" });
    await financialReportsApi.ask("Còn đầu kỳ?", resolved.turn_id);

    expect(JSON.parse(fetchMock.mock.calls[0]?.[1].body)).toEqual({ question: "Tổng tài sản là bao nhiêu?" });
    expect(fetchMock.mock.calls[1]?.[0]).toBe(`${apiBase}/financial-reports/questions/turn-1/clarify`);
    expect(JSON.parse(fetchMock.mock.calls[1]?.[1].body)).toEqual({ revision: 1, text: "Hòa Phát" });
    expect(JSON.parse(fetchMock.mock.calls[2]?.[1].body)).toEqual({ question: "Còn đầu kỳ?", previous_turn_id: "turn-1" });
  });

  it.each([
    [409, "FINANCIAL_REPORT_DOCUMENT_CHOICE_REQUIRED", /thêm tên hoặc mã công ty/],
    [404, "FINANCIAL_REPORT_COMPANY_NOT_REGISTERED", /Chưa có báo cáo của doanh nghiệp này/],
    [409, "FINANCIAL_REPORT_EDITION_NOT_AVAILABLE", /đúng kỳ hoặc phạm vi đã hỏi/],
    [409, "FINANCIAL_REPORT_MULTI_COMPANY", /một doanh nghiệp mỗi lượt/],
  ] as const)("maps routing failure %s %s to recovery guidance", async (status, code, message) => {
    vi.stubGlobal("localStorage", { getItem: () => "capability_for_financial_report_testing_012345" });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(Response.json({ detail: code }, { status })));
    await expect(financialReportsApi.ask("Lợi nhuận là bao nhiêu?")).rejects.toMatchObject({ status, code, message: expect.stringMatching(message) });
  });
});
