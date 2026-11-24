import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";

import { PlanQueryResult } from "../../src/features/chat/ChatConversationPage";
import type { QueryResponse } from "../../src/types/api";
import { chatWarnings, compactLegacyNewsAnswer, finalSynthesisMode, newsAnswerText, newsAnswerWarnings, newsProcessingWarnings, nonSynthesisWarnings, processingWarnings, uniqueNewsCounts, warningsWithoutSynthesisMarkers } from "../../src/features/news/newsPresentation";

describe("news result presentation", () => {
  it("keeps ancillary retrieval failures and discarded article diagnostics in expandable details", () => {
    const diagnostics = ["RSS discovery failed for Vietstock.", "SearxNG discovery failed for publishers.",
      "Article retrieval failed for https://example.org/blocked", "publication_time_unknown_excluded"];
    const warnings = [...diagnostics, "news_source_conflict_detected", "unknown_future_warning"];
    expect(newsAnswerWarnings(warnings, "Nội dung có nguồn.")).toEqual(["news_source_conflict_detected", "unknown_future_warning"]);
    expect(newsProcessingWarnings(warnings)).toEqual(diagnostics);
    expect(warnings).toContain("RSS discovery failed for Vietstock.");
  });

  it("does not repeat specific missing-evidence and conflict limits already in the answer", () => {
    const answer = "Nguồn xác nhận lịch thanh toán; chưa xác nhận đã chi trả. Các nguồn còn mâu thuẫn.";
    expect(newsAnswerWarnings(["news_answer_coverage_incomplete", "news_source_conflict_detected", "unknown_future_warning"], answer)).toEqual(["unknown_future_warning"]);
    expect(newsAnswerWarnings(["news_source_conflict_detected"], "Thông tin có nguồn.")).toEqual(["news_source_conflict_detected"]);
  });

  it("drops only the old generic provider preface for a supported historical question", () => {
    const claims = [{ statement: "Cổ tức 2024 là 20% bằng cổ phiếu.", source_url: "https://example.org/dividend" }];
    const old = "Một số nguồn chưa đọc được; kết quả dựa trên các nguồn đã dẫn.\n\nCổ tức 2024 là 20% bằng cổ phiếu.";
    expect(newsAnswerText(old, "HPG chia cổ tức 2024 thế nào?", claims, [])).toBe("Cổ tức 2024 là 20% bằng cổ phiếu.");
    expect(newsAnswerText(old, "Có cập nhật mới về cổ tức 2024 trong 48 giờ qua?", claims, [])).toBe(old);
    expect(newsAnswerText(old, "HPG chia cổ tức 2024 thế nào?", [], [])).toBe(old);
    expect(newsAnswerText(old, "HPG chia cổ tức 2024 thế nào?", claims, ["news_answer_coverage_incomplete"])).toBe(old);
    expect(newsAnswerText(old, "", claims, [])).toBe(old);
  });

  it("shows historical answers without a generic warning box while retaining source errors in details", () => {
    const result: QueryResponse = {
      trace_id: "news-history-limit", status: "partial", answer: "", claims: [], warnings: [], dataset_snapshot_id: "news-history",
      sections: [{ task_id: "news-history", service: "news", status: "source_limited",
        answer: "Một số nguồn chưa đọc được; kết quả dựa trên các nguồn đã dẫn.\n\nCổ tức HPG năm 2024 là 20% bằng cổ phiếu.",
        claims: [{ statement: "Cổ tức là 20% bằng cổ phiếu.", claim_type: "news_fact", source_url: "https://example.org/dividend" }],
        warnings: ["RSS discovery failed for Vietstock.", "publication_time_unknown_excluded"],
      }],
    };
    const html = renderToStaticMarkup(createElement(MemoryRouter, null,
      createElement(PlanQueryResult, { result, current: true, question: "HPG chia cổ tức 2024 thế nào?", onFinancialReply() {}, onPlanReply() {} }),
    ));
    const details = html.match(/<details class="news-processing-details">[\s\S]*?<\/details>/)?.[0] ?? "";
    const visible = html.replace(details, "");
    expect(visible).toContain("20% bằng cổ phiếu");
    expect(visible).toContain("Hoàn tất một phần");
    expect(visible).not.toContain("Giới hạn dữ liệu");
    expect(visible).not.toContain("Một số nguồn chưa đọc được");
    expect(visible).not.toContain("Chưa đọc được nguồn cập nhật Vietstock");
    expect(details).toContain("RSS discovery failed for Vietstock.");
    expect(details).toContain("publication_time_unknown_excluded");
  });

  it("keeps a failed freshness request and a missing payment confirmation explicit beside the answer", () => {
    const answer = "Chưa cập nhật được tin trong 48 giờ; hiện chỉ có tin đã lưu.\n\nNguồn xác nhận lịch thanh toán, chưa xác nhận đã chi trả.";
    const result: QueryResponse = {
      trace_id: "news-fresh-limit", status: "partial", answer, claims: [], warnings: [], dataset_snapshot_id: "news-fresh",
      sections: [{ task_id: "news-fresh", service: "news", status: "source_limited", answer,
        claims: [{ statement: "Lịch thanh toán.", claim_type: "news_fact", source_url: "https://example.org/payment" }],
        warnings: ["news_discovery_unavailable", "news_answer_coverage_incomplete"],
      }],
    };
    const html = renderToStaticMarkup(createElement(MemoryRouter, null,
      createElement(PlanQueryResult, { result, current: true, question: "Tin mới trong 48 giờ?", onFinancialReply() {}, onPlanReply() {} }),
    ));
    expect(html).toContain("Chưa cập nhật được tin trong 48 giờ");
    expect(html).toContain("chưa xác nhận đã chi trả");
    expect(html).not.toContain("Giới hạn dữ liệu");
    expect(html).not.toContain("Chưa đủ bằng chứng cho mọi ý");
    expect(html).toContain("news_discovery_unavailable");
  });

  it("compacts only saved generated preambles and preserves the missing-evidence answer", () => {
    const body = "Chưa có nguồn xác nhận việc chi trả đã hoàn tất.\n\nNguồn A xác nhận lịch dự kiến. [Đọc bài](https://example.org/story)";
    const saved = [
      "**Nguồn: đã thử cập nhật web, nhưng kiểm tra chưa đầy đủ.** Một số nguồn hoặc nội dung chưa đọc được; các nguồn dùng được vẫn được giữ để trả lời.",
      "Có 4 phiên bản bài được dẫn vừa thu nhận trong lượt này.",
      "**Đang đối chiếu thông tin bạn nêu.** Các đoạn bên dưới liên quan đến chủ thể và diễn biến được hỏi.",
      "**Cách tổng hợp:** Bản tổng hợp AI chưa đạt kiểm tra bằng chứng; phần trả lời dưới đây dùng phản hồi dự phòng theo nguồn đã kiểm.",
      body,
    ].join("\n\n");
    expect(compactLegacyNewsAnswer(saved)).toBe("Một số nguồn chưa đọc được; kết quả dựa trên các nguồn đã dẫn.\n\n" + body);
    expect(saved).toContain("Có 4 phiên bản bài");
    expect(saved).toContain("Bản tổng hợp AI chưa đạt");
  });

  it.each([
    ["**Nguồn: cập nhật web chưa thực hiện được.** Mình tiếp tục dùng nguồn đã lưu; chưa thể kết luận có hay không có tin mới trên web.", "Chưa cập nhật được tin trên web; kết quả dựa trên kho đã lưu."],
    ["**Nguồn: kho đã lưu.** Lượt này không tìm thêm bài trên web.", "Theo tin đã lưu trong kho; không tìm thêm trên web."],
    ["**Nguồn: dữ liệu tại mốc đã chọn.** Lượt này không tìm web; chỉ dùng phiên bản nguồn đã có tại thời điểm phân tích.", "Dữ liệu tại mốc bạn chọn; không tìm thêm trên web."],
  ])("retains source-mode limits from the exact old preamble", (old, current) => {
    expect(compactLegacyNewsAnswer(`${old}\n\nNội dung có nguồn.`)).toBe(`${current}\n\nNội dung có nguồn.`);
  });

  it("keeps a corrected subject and unverified user amount while dropping processing metadata", () => {
    const old = [
      "**Nguồn: đã cập nhật web và đối chiếu kho.** Kết quả trong phạm vi các nguồn và thời gian đã kiểm, không phải toàn bộ tin trên web.",
      "Mình hiểu tên bạn nhập là **Hòa Phát**.",
      "Số tiền bạn nhớ là chi tiết cần kiểm chứng; không tự coi đó là tiền doanh nghiệp thực chi, mất vốn hóa hay tài sản cá nhân.",
      "**Cách tổng hợp:** Theo nguồn và quy tắc đã kiểm; không dùng tổng hợp AI.",
      "Chưa đủ nguồn xác nhận con số này.",
    ].join("\n\n");
    expect(compactLegacyNewsAnswer(old)).toBe("Mình hiểu tên bạn nhập là **Hòa Phát**.\n\nChưa xác minh được số tiền bạn nêu.\n\nChưa đủ nguồn xác nhận con số này.");
  });

  it.each([
    "Theo BCTC riêng FPT, tiền cuối kỳ là 2.655.261.460.729 đồng.\n\n**Cách tổng hợp:** Theo nguồn và quy tắc đã kiểm; không dùng tổng hợp AI.",
    "> **Nguồn: kho đã lưu.** Lượt này không tìm thêm bài trên web.\n\nĐây là trích dẫn trong bài.",
    "Bài báo viết:\n\nCó 4 phiên bản bài được dẫn vừa thu nhận trong lượt này.",
    "**Chưa xác minh được thông tin bạn nêu.** Các nguồn còn mâu thuẫn.",
  ])("leaves financial answers, article quotes and substantive limitations intact", (answer) => {
    expect(compactLegacyNewsAnswer(answer)).toBe(answer);
  });

  it("counts unique articles and publishers across repeated evidence spans", () => {
    const result = uniqueNewsCounts([
      {
        claim_type: "news_fact",
        evidence: [
          { source_document_id: "doc-a", source: "VnExpress", url: "https://vnexpress.net/story", quote: "first" },
          { source_document_id: "doc-b", source: "VnExpress", url: "https://vnexpress.net/other", quote: "second" },
        ],
      },
      {
        claim_type: "news_fact",
        evidence: [
          { source_document_id: "doc-a", source: "VnExpress", url: "https://vnexpress.net/story", quote: "same article" },
          { source_document_id: "doc-c", source: "Tuổi Trẻ", url: "https://tuoitre.vn/story", quote: "third" },
        ],
      },
      {
        claim_type: "market_metric",
        evidence: [{ source_document_id: "market:snapshot-1", source: "SSI", url: "https://ssi.com.vn/market" }],
      },
    ]);

    expect(result).toEqual({ articles: 3, sources: 2 });
  });

  it("shows successful synthesis stages as neutral modes, not limitations", () => {
    const warnings = ["news_final_synthesis_llm", "multi_source"];
    expect(finalSynthesisMode(warnings)).toMatchObject({
      label: "Tổng hợp cuối bằng mô hình ngôn ngữ",
      tone: "neutral",
    });
    expect(nonSynthesisWarnings(warnings)).toEqual(["multi_source"]);
    expect(warningsWithoutSynthesisMarkers(warnings)).toEqual(["multi_source"]);
  });

  it("keeps failed synthesis states visibly distinct", () => {
    expect(finalSynthesisMode(["news_final_synthesis_unavailable"])).toMatchObject({
      label: "Tổng hợp cuối chưa khả dụng",
      tone: "warning",
    });
    expect(nonSynthesisWarnings(["news_final_synthesis_unavailable", "no_citable_news_evidence"])).toEqual([
      "news_final_synthesis_unavailable",
      "no_citable_news_evidence",
    ]);
    expect(warningsWithoutSynthesisMarkers(["news_final_synthesis_unavailable", "no_citable_news_evidence"])).toEqual([
      "no_citable_news_evidence",
    ]);
  });

  it("moves processing codes out of chat warnings while retaining evidence limits and original diagnostics", () => {
    const technical = [
      "news_final_synthesis_rules", "news_final_synthesis_rejected", "news_synthesis_rejected_numbers",
      "news_synthesis_budget", "news_llm_ranking_unavailable_using_saved_evidence", "ai_query_planner_fallback",
    ];
    const limits = [
      "news_discovery_unavailable", "news_source_conflict_detected", "news_answer_coverage_incomplete",
      "no_citable_news_evidence", "ai_query_planner_partial_fallback", "quote_may_be_stale",
      "unknown_future_warning",
    ];
    const warnings = [...technical, ...limits];
    expect(chatWarnings(warnings)).toEqual(limits);
    expect(processingWarnings(warnings)).toEqual(technical);
    expect(warnings).toEqual([...technical, ...limits]);
    expect(nonSynthesisWarnings(warnings)).toContain("news_final_synthesis_rejected");
    expect(nonSynthesisWarnings(warnings)).toContain("news_synthesis_rejected_numbers");
  });

  it("keeps synthesis diagnostics collapsed while answer, source counts and conflicts remain visible", () => {
    const result: QueryResponse = {
      trace_id: "news-notice-test", status: "success", answer: "Kết quả tin đã có nguồn.",
      claims: [], warnings: [], dataset_snapshot_id: "news-notice-snapshot",
      sections: [{
        task_id: "news-a", service: "news", status: "complete", answer: "Kết quả tin đã có nguồn.",
        warnings: ["news_final_synthesis_rules", "news_final_synthesis_rejected", "news_synthesis_rejected_numbers", "news_source_conflict_detected"],
        claims: [{
          statement: "Thông tin cần đối chiếu giữa các nguồn.", claim_type: "news_fact",
          evidence: [{ source_document_id: "doc-a", source: "Nguồn A", url: "https://example.org/story", quote: "Nội dung gốc" }],
        }],
      }],
    };
    const html = renderToStaticMarkup(createElement(MemoryRouter, null,
      createElement(PlanQueryResult, { result, current: true, onFinancialReply() {}, onPlanReply() {} }),
    ));
    const details = html.match(/<details class="news-processing-details">[\s\S]*?<\/details>/)?.[0] ?? "";
    expect(details).toContain("<summary>Chi tiết xử lý</summary>");
    expect(details).not.toContain(" open");
    expect(details).toContain("Chưa đạt kiểm tra tổng hợp");
    expect(details).toContain("news_synthesis_rejected_numbers");
    const visible = html.replace(details, "");
    expect(visible).toContain("Kết quả tin đã có nguồn.");
    expect(visible).toContain("1 bài");
    expect(visible).toContain("1 nguồn");
    expect(visible).toContain("Một số nguồn có thông tin mâu thuẫn");
    expect(visible).not.toContain("Chưa đạt kiểm tra tổng hợp");
    expect(visible).not.toContain("news_synthesis_rejected_numbers");
  });
});
