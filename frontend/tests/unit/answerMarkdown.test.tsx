import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import type { QueryClaim } from "../../src/types/api";
import { MarkdownAnswer, resolveVerifiedCitationTarget } from "../../src/features/chat/AnswerMarkdown";

const claims: QueryClaim[] = [
  {
    id: "claim-a",
    statement: "Nguồn A ghi nhận thông tin này.",
    source: "Nguồn A",
    evidence: [{ source_document_id: "doc-a", source_url: "https://example.org/a", source: "Nguồn A", published_at: "2026-10-01T10:00:00Z" }],
  },
  {
    id: "claim-b",
    statement: "Nguồn B ghi nhận thông tin khác.",
    source: "Nguồn B",
    evidence: [{ source_document_id: "doc-b", source_url: "https://example.org/b", source: "Nguồn B", published_at: "2026-10-02T10:00:00Z" }],
  },
];

describe("answer Markdown", () => {
  it("renders headings, lists, quotes, code, and tables as semantic React markup", () => {
    const html = renderToStaticMarkup(createElement(MarkdownAnswer, { text: [
      "## Diễn biến",
      "",
      "- Điểm thứ nhất",
      "- Điểm thứ hai",
      "",
      "> Cần kiểm tra thêm.",
      "",
      "| Mã | Thay đổi |",
      "|:---|---:|",
      "| FPT | +1,2% |",
      "",
      "Mã `FPT`.",
      "",
      "```text",
      "x < y",
      "```",
    ].join("\n") }));

    expect(html).toContain("<h3>Diễn biến</h3>");
    expect(html).toContain("<ul>");
    expect(html).toContain("<blockquote>");
    expect(html).toContain("<table>");
    expect(html).toContain("text-align:right");
    expect(html).toContain("<code>FPT</code>");
    expect(html).toContain("<pre><code>x &lt; y</code></pre>");
  });

  it("allows safe web links and renders unsafe destinations as plain text", () => {
    const html = renderToStaticMarkup(createElement(MarkdownAnswer, { text: "[Bài gốc](https://example.org/article) · [không an toàn](javascript:alert(1))" }));

    expect(html).toContain('href="https://example.org/article"');
    expect(html).toContain("không an toàn");
    expect(html).not.toContain("javascript:");
    expect(html).not.toContain("href=\"data:");
  });

  it("resolves only numbered source links whose URL and backend ordinal map to an actual evidence document", () => {
    expect(resolveVerifiedCitationTarget("1. Nguồn A, 01/10/2026", "https://example.org/a", claims)).toEqual({
      sourceDocumentId: "doc-a",
      claimIndexes: [0],
    });
    expect(resolveVerifiedCitationTarget("2. Nguồn B, 02/10/2026", "https://example.org/b", claims)?.sourceDocumentId).toBe("doc-b");
    expect(resolveVerifiedCitationTarget("1. Nguồn A", "https://example.org/b", claims)).toBeUndefined();
    expect(resolveVerifiedCitationTarget("1. Nguồn A", "javascript:alert(1)", claims)).toBeUndefined();
    expect(resolveVerifiedCitationTarget("[1]", "https://example.org/a", claims)).toBeUndefined();
  });

  it("keeps the evidence button and offers the same article in a separate tab", () => {
    const html = renderToStaticMarkup(createElement(MarkdownAnswer, {
      text: "Tham chiếu tự do [1]. Nguồn kiểm chứng: [1. Nguồn A, 01/10/2026](<https://example.org/a>).",
      citationClaims: claims,
      onCitation: () => undefined,
    }));

    expect(html).toContain("Tham chiếu tự do [1].");
    expect(html).toContain('class="markdown-citation"');
    expect(html).toContain("1. Nguồn A, 01/10/2026");
    expect(html.match(/class="markdown-citation"/g)).toHaveLength(1);
    expect(html).toContain('class="markdown-original-source" href="https://example.org/a" target="_blank" rel="noopener noreferrer"');
    expect(html).toContain('Mở bài báo gốc: 1. Nguồn A, 01/10/2026 (tab mới)');
    expect(html).toContain('Bài báo gốc');
    expect(html).toMatch(/<\/button><a class="markdown-original-source"/);
  });

  it("escapes answer-provided HTML instead of creating executable elements", () => {
    const html = renderToStaticMarkup(createElement(MarkdownAnswer, { text: '<img src=x onerror="alert(1)">' }));
    expect(html).not.toContain("<img");
    expect(html).toContain("&lt;img");
  });
});
