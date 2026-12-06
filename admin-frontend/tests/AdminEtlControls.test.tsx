import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AdminFinancialCatalog, AdminFinancialEtl, AdminRssWorker } from "../src/api/adminApi";
import { AdminFinancialEtlControls, AdminRssControls, ReportEvidence, useAdminFinancialEtl } from "../src/features/AdminEtlControls";
import { AdminFinancialPanel } from "../src/features/AdminSourcesPanels";

function FinancialControls() {
  const query = useAdminFinancialEtl();
  return <AdminFinancialEtlControls csrf="test-csrf" query={query} />;
}

function renderFinancial(data: AdminFinancialEtl, catalog?: AdminFinancialCatalog) {
  const client = new QueryClient();
  client.setQueryData(["admin", "financial-etl"], data);
  if (catalog) client.setQueryData(["admin", "financial", { ticker: "", period: "", scope: "" }, 0], catalog);
  return renderToStaticMarkup(<QueryClientProvider client={client}>
    {catalog ? <AdminFinancialPanel openEtl={() => {}} /> : <FinancialControls />}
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
      schedule: { enabled: true, time: "20:00", timezone: "Asia/Ho_Chi_Minh", next_run_at: null, scan_only: true },
      latest_run: { state: "crashed", at: null },
      last_collection: { tickers: ["PMS", "FPT"], complete: true, new_jobs: 0, scan_only: true },
      pending_review: { count: 1, items: [{ ticker: "HPG", observed_at: null }] },
      active_scan: null, can_scan: false, can_edit_schedule: true,
    });
    expect(html).toContain("Worker chưa sẵn sàng");
    expect(html).toContain("20:00 mỗi ngày · Đang bật");
    expect(html).toContain("Đang chờ Prefect xếp lịch");
    expect(html).toContain("Thu và kiểm tra PDF");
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

  it("puts reports into one queue and shows catalog evidence on the exact PDF row", () => {
    const ptx = { document_id: "ptx", ticker: "PTX", title: "PTX · Quý III", period_end: "2026-09-30",
      period: null, scope: "combined", provenance: "cafef", sha256: "a".repeat(64),
      pdf_url: "/api/v1/admin/financial/documents/ptx/pdf", index_state: "confirmed", current: true };
    const data: AdminFinancialEtl = {
      configured: true, runner: "ready", schedule: null, latest_run: null,
      pending_review: { count: 1, items: [{ ticker: "ACB", observed_at: null }] },
      ready_for_processing: 1,
      ready_reports: { count: 1, items: [{ ticker: "HPG", observed_at: null,
        identity_evidence: { period: { value: "2026-Q3", page: 2 } } }] },
      already_in_catalog: { count: 1, items: [{ ticker: "PTX", observed_at: null, sha256: ptx.sha256,
        matched_catalog: "serving", pdf_url: "/other-reference/pdf",
        identity_evidence: { scope: { value: "combined", page: 9 } } }] },
      active_scan: null, can_scan: true, can_edit_schedule: false,
    };
    const catalog = renderFinancial(data, {
      observed_at: "2026-11-25T01:05:00Z", catalog_status: "serving", release: null,
      worker: { status: "ready", observed_at: null, startup_status: "ready" }, update: null,
      items: [ptx, { ...ptx, document_id: "ptx-other", title: "PTX · Quý II", sha256: "b".repeat(64) }],
      total: 2, offset: 0, limit: 25,
    });
    const html = renderFinancial(data);
    expect(html).toContain("1 hồ sơ quét được đã có trong kho.");
    expect(html).toContain("1 cần kiểm tra · 1 chờ đưa vào kho");
    expect(html).toContain("Cần kiểm tra");
    expect(html).toContain("Chờ đưa vào kho");
    expect(html).not.toContain("Hồ sơ đã xác minh PDF");
    expect(html).not.toContain("Hồ sơ đã khớp với kho");
    expect(html).toContain("Quý 3/2026");
    expect(catalog.match(/href="\/api\/v1\/admin\/financial\/documents\/ptx\/pdf#page=9"/g)).toHaveLength(1);
    expect(catalog).not.toContain("/other-reference/pdf");
  });

  it("uses the verified reporting period in the queue and keeps the source title in the details", () => {
    const sourceTitle = "Báo cáo tài chính hợp nhất quý 2 năm 2023";
    const html = renderFinancial({
      configured: true, runner: "ready", schedule: null, latest_run: null,
      pending_review: { count: 1, items: [{ ticker: "ACB", observed_at: null, title: "Nguồn chưa xác minh" }] },
      ready_reports: { count: 3, items: [
        { ticker: "VCB", observed_at: null, title: sourceTitle,
          verified_period: { frequency: "semiannual", year: 2023, quarter: null },
          identity_evidence: { scope: { value: "consolidated", page: 1 }, period: { value: "2023-06-30", page: 1 } } },
        { ticker: "BID", observed_at: null, verified_period: { frequency: "quarterly", year: 2023, quarter: 2 } },
        { ticker: "FPT", observed_at: null, verified_period: { frequency: "annual", year: 2024, quarter: null } },
      ] },
      active_scan: null, can_scan: true, can_edit_schedule: false,
    });
    expect(html).toContain("<div>BCTC hợp nhất · Bán niên 2023</div>");
    expect(html).toContain("Bán niên 2023 · Chốt 30/06/2023");
    expect(html).toContain(`Nhãn từ nguồn · ${sourceTitle}`);
    expect(html).not.toContain(`<div>${sourceTitle}</div>`);
    expect(html).toContain("<div>BCTC · Quý 2/2023</div>");
    expect(html).toContain("<div>BCTC · Năm 2024</div>");
    expect(html).toContain("<div>Nguồn chưa xác minh</div>");
  });

  it.each([
    ["2026-Q3", "Quý 3/2026"], ["2026-H1", "Bán niên 2026"], ["2026", "Năm 2026"],
  ])("links CafeF evidence for %s without claiming a PDF page", (period, label) => {
    const source = "https://cafef.vn/du-lieu/ptx-3000000/bao-cao.chn";
    const html = renderToStaticMarkup(<ReportEvidence report={{
      ticker: "PTX", observed_at: null, identity_source: "cafef_disclosure",
      source_url: source, pdf_url: "/api/v1/admin/financial/etl/ready/PTX/pdf",
      identity_evidence: { period: { value: period, page: null } },
    }} />);
    expect(html).toContain(label);
    expect(html).toContain(`href="${source}"`);
    expect(html.match(/Theo công bố CafeF/g)).toHaveLength(1);
    expect(html).toContain("Chưa xác nhận");
    expect(html).not.toContain("#page=");
  });
});
