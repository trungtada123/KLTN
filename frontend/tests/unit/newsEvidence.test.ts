import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ClaimEvidence, evidenceTime, safeSourceUrl, verificationLabel } from "../../src/features/news/ClaimEvidence";

describe("news evidence presentation", () => {
  it("keeps a single-source report attributed and links the original article", () => {
    const html = renderToStaticMarkup(createElement(ClaimEvidence, { claim: {
      id: "news-1", statement: "Theo nguồn X, doanh nghiệp đã công bố kế hoạch.", claim_type: "news_fact",
      support_status: "reported", source: "Nguồn X", source_url: "https://example.org/article",
      evidence: [{ source: "Nguồn X", url: "https://example.org/article", quote: "Đã công bố kế hoạch." }],
    } }));
    expect(html).toContain("Theo nguồn đưa tin");
    expect(html).toContain("https://example.org/article");
    expect(html).toContain("Đã công bố kế hoạch.");
    expect(html).toContain("<details><summary>Bằng chứng 1:");
    expect(html).not.toContain("<details open");
    expect(html).not.toContain("đối soát SSI");
    expect(html).not.toContain("Đã đối chiếu");
  });
  it("does not turn impact hypotheses into verified facts", () => {
    const html = renderToStaticMarkup(createElement(ClaimEvidence, { claim: {
      statement: "Nếu chi phí vốn tăng, chi phí tài chính có thể tăng.", claim_type: "impact_hypothesis",
      support_status: "reported",
    } }));
    expect(html).toContain("Giả thuyết có điều kiện");
    expect(html).toContain("chưa chứng minh");
  });
  it("shows disputed claims and rejects executable or credential URLs", () => {
    expect(verificationLabel("disputed")).toBe("Nguồn có mâu thuẫn");
    expect(safeSourceUrl("javascript:alert(1)")).toBeUndefined();
    expect(safeSourceUrl("https://user:password@example.org")).toBeUndefined();
    expect(safeSourceUrl("/relative")).toBeUndefined();
    expect(evidenceTime("unknown")).toBe("Chưa xác minh thời gian");
  });
  it("escapes untrusted source text", () => {
    const html = renderToStaticMarkup(createElement(ClaimEvidence, { claim: {
      evidence: [{ quote: '<script>alert("test")</script>', url: "javascript:alert(1)" }],
    } }));
    expect(html).not.toContain("<script>");
    expect(html).not.toContain('href="javascript:');
  });
});
