import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import type { AdminServiceStatus } from "../src/api/adminApi";
import { AdminServicesPanel } from "../src/features/AdminSourcesPanels";

it("shows the retained failure count alongside the Telegram polling status", () => {
  const checkedAt = "2026-12-06T08:59:56Z";
  const unknown = { status: "unknown", observed_at: null };
  const receipt: AdminServiceStatus = {
    checked_at: checkedAt,
    ssi: {
      history: { ...unknown, snapshot_id: null, as_of: null },
      realtime: { ...unknown, stream_state: null, last_trade_at: null },
    },
    financial: { ...unknown, startup_status: null },
    prefect: { configured: false, runner: "unconfirmed", schedule: null, latest_run: null },
    telegram: { status: "polling", observed_at: checkedAt, active_updates: 0, failed_updates: 1 },
    rss: { status: "idle", heartbeat_at: null, interval_seconds: null, next_due_at: null },
    gemini: { ...unknown, configured: null, model: null, fallback_model: null, config_observed_at: null, stages: [] },
  };
  const client = new QueryClient();
  client.setQueryData(["admin", "services"], receipt);
  const html = renderToStaticMarkup(<QueryClientProvider client={client}><AdminServicesPanel /></QueryClientProvider>);
  expect(html).toContain("Đang nhận tin nhắn");
  expect(html).toContain("0 lượt đang xử lý");
  expect(html).toContain("1 lượt thất bại trong lịch sử lưu giữ");
});
