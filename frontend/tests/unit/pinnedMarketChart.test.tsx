import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it } from "vitest";

import { FullMarketAssetPage } from "../../src/features/asset/FullMarketAssetPage";

function renderPage(current: "pending" | "error", snapshot: "ready" | "pending" | "error", pinned = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryOnMount: false } } });
  const currentQuery = client.getQueryCache().build(client, { queryKey: ["market-full-history", "FPT"] });
  if (current === "error") currentQuery.setState({ status: "error", error: new Error("Current history unavailable") });
  const snapshotQuery = client.getQueryCache().build(client, { queryKey: ["snapshot-history", "historical-snapshot", "FPT"] });
  if (snapshot === "ready") client.setQueryData(snapshotQuery.queryKey, {
    dataset_snapshot_id: "historical-snapshot",
    snapshot: { content_hash: "fixed-snapshot-sha256", replay_notice: "Historical evidence", rejected_count: 2 },
    bars: ["2025-01-01", "2026-11-01"].map((timestamp) => ({
      ticker: "FPT", timestamp, available_at: timestamp,
      open: 100, high: 110, low: 99, close: 105, volume: 1000,
    })),
  });
  if (snapshot === "error") snapshotQuery.setState({ status: "error", error: new Error("Snapshot unavailable") });
  try {
    return renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[`/asset/FPT${pinned ? "?snapshot=historical-snapshot" : ""}`]}>
          <Routes><Route path="/asset/:ticker" element={<FullMarketAssetPage />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  } finally {
    client.clear();
  }
}

describe("pinned Market chart independence from current quotes", () => {
  it.each(["pending", "error"] as const)("renders the pinned chart and provenance while current history is %s", (current) => {
    const html = renderPage(current, "ready");
    expect(html).toContain("Biểu đồ giá nến");
    expect(html).toContain("Snapshot: historical-snapshot");
    expect(html).toContain("SHA-256: fixed-snapshot-sha256");
    expect(html).toContain("Historical evidence");
    expect(html).toContain("Đã cách ly 2 dòng sai từ nguồn");
    expect(html).toContain('aria-pressed="true">1Y</button>');
    expect(html).toContain("1 nến trong khoảng xem");
    expect(html).toContain("báo giá phía trên được cập nhật riêng");
    expect(html).not.toContain("Revision:");
    expect(html).not.toContain("Giá nguồn (đồng/cp)");
    if (current === "error") expect(html).toContain("Chưa đọc được mã từ kho thị trường");
  });

  it("shows snapshot failure and its retry when current history also fails", () => {
    const html = renderPage("error", "error");
    expect(html).toContain("Chưa đọc được snapshot đã chọn");
    expect(html).toContain("Thử đọc lại snapshot");
    expect(html).not.toContain("Biểu đồ giá nến");
  });

  it("shows snapshot loading while current history fails", () => {
    const html = renderPage("error", "pending");
    expect(html).toContain("Đang tải đúng dữ liệu đã chọn…");
    expect(html).not.toContain("Thử đọc lại snapshot");
  });

  it("keeps the unpinned current-history failure behavior", () => {
    const html = renderPage("error", "ready", false);
    expect(html).toContain("Chưa đọc được mã từ kho thị trường");
    expect(html).not.toContain("Biểu đồ giá nến");
    expect(html).not.toContain("Snapshot:");
    expect(html).not.toContain("Chưa có phiên lịch sử hợp lệ");
  });
});
