import { describe, expect, it } from "vitest";

import { finalSynthesisMode, nonSynthesisWarnings, uniqueNewsCounts, warningsWithoutSynthesisMarkers } from "../../src/features/news/newsPresentation";

describe("news result presentation", () => {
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
});
