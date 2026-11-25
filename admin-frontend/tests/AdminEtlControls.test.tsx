import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AdminFinancialEtl, AdminRssWorker } from "../src/api/adminApi";
import { AdminFinancialEtlControls, AdminRssControls } from "../src/features/AdminEtlControls";

function renderFinancial(data: AdminFinancialEtl) {
  const client = new QueryClient();
  client.setQueryData(["admin", "financial-etl"], data);
  return renderToStaticMarkup(<QueryClientProvider client={client}>
    <AdminFinancialEtlControls csrf="test-csrf" />
  </QueryClientProvider>);
}

function renderRss(data: AdminRssWorker) {
  const client = new QueryClient();
  client.setQueryData(["admin", "rss-worker"], data);
  return renderToStaticMarkup(<QueryClientProvider client={client}>
    <AdminRssControls csrf="test-csrf" />
  </QueryClientProvider>);
}

describe("ETL operator controls", () => {
  it("shows an enabled financial schedule independently of a runner that is not ready", () => {
    const html = renderFinancial({
      configured: true, runner: "offline",
      schedule: { enabled: true, time: "20:00", timezone: "Asia/Ho_Chi_Minh", next_run_at: null },
      latest_run: { state: "crashed", at: null },
      last_collection: { tickers: ["PMS", "FPT"], complete: true, new_jobs: 0, scan_only: true },
      pending_review: { count: 1, items: [{ ticker: "HPG", observed_at: null }] },
      active_scan: null, can_scan: false, can_edit_schedule: true,
    });
    expect(html).toContain("Worker chưa sẵn sàng");
    expect(html).toContain("20:00 mỗi ngày · Đang bật");
    expect(html).toContain("HPG");
    expect(html).toContain("PMS, FPT");
    expect(html).toContain("0 hồ sơ mới");
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Quét nguồn ngay<\/button>/);
    expect(html).toContain("Tạm dừng lịch");
  });

  it("uses the RSS worker state and prevents another submission while a request is queued", () => {
    const html = renderRss({
      status: "idle", heartbeat_at: null, interval_seconds: 1800, next_due_at: null,
      request: { id: "r1", status: "queued", queued_at: "2026-11-25T08:05:00+07:00",
        started_at: null, completed_at: null, outcome: null },
    });
    expect(html).toContain("Đã xếp lượt");
    expect(html).toContain("30 phút");
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Thu RSS ngay<\/button>/);
  });
});
