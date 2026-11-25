import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { adminApi, AdminApiError } from "../src/api/adminApi";
import { AdminPage } from "../src/features/AdminPage";
import { FullMarketDashboard } from "../../frontend/src/features/market/FullMarketDashboard";

afterEach(()=>vi.unstubAllGlobals());
function renderPage(admin:boolean,configured=true){
  const client=new QueryClient({defaultOptions:{queries:{retry:false}}});
  client.setQueryData(["admin","access"],{configured});
  client.setQueryData(["admin","session"],null);
  return renderToStaticMarkup(<QueryClientProvider client={client}><MemoryRouter>{admin?<AdminPage/>:<FullMarketDashboard/>}</MemoryRouter></QueryClientProvider>);
}
describe("operator boundary",()=>{
  it("does not put snapshot management or ETL logs on the public market screen",()=>{
    const html=renderPage(false);
    expect(html).toContain("Mã và báo giá đã lưu");
    expect(html).not.toContain("Nhật ký ETL");
    expect(html).not.toContain("Thông tin vận hành");
    expect(html).not.toContain("Lịch sử đã kiểm tra");
  });
  it("shows login rather than admin content without a server session",()=>{
    const html=renderPage(true);
    expect(html).toContain("Đăng nhập quản trị");
    expect(html).toContain('type="password"');
    expect(html).not.toContain("Nhật ký ETL thị trường gần đây");
  });
  it("requires bootstrap instead of shipping a default password",()=>{
    const html=renderPage(true,false);
    expect(html).toContain("Chưa thiết lập quản trị");
    expect(html).not.toContain('type="password"');
  });
  it("uses the operator cookie, no demo identity, no cached responses",async()=>{
    const mock=vi.fn().mockResolvedValue(new Response('{"configured":true}'));
    vi.stubGlobal("fetch",mock);
    await adminApi.access();
    expect(mock.mock.calls[0]![0]).toBe("/api/v1/admin/access");
    expect(mock.mock.calls[0]![1]).toMatchObject({credentials:"same-origin",cache:"no-store"});
    expect(JSON.stringify(mock.mock.calls[0]![1])).not.toContain("X-User-ID");
  });
  it("binds a mutation to the current session CSRF token",async()=>{
    const mock=vi.fn().mockResolvedValue(new Response('{"queued":["AAA"]}'));
    vi.stubGlobal("fetch",mock);
    await adminApi.retry(["AAA"],"session-csrf");
    expect(mock.mock.calls[0]![1].headers["X-Admin-CSRF"]).toBe("session-csrf");
    expect(JSON.parse(mock.mock.calls[0]![1].body)).toEqual({tickers:["AAA"]});
  });
  it("uses the audited operator routes for feed and schedule requests", async () => {
    const mock = vi.fn(async () => new Response("{}"));
    vi.stubGlobal("fetch", mock);
    await adminApi.scanFinancial("session-csrf");
    await adminApi.updateFinancialSchedule({ time: "21:30", enabled: false }, "session-csrf");
    await adminApi.refreshRss("session-csrf");
    expect(mock).toHaveBeenNthCalledWith(1, "/api/v1/admin/financial/etl/scan", expect.objectContaining({
      method: "POST", headers: expect.objectContaining({ "X-Admin-CSRF": "session-csrf" }), body: "{}",
    }));
    expect(mock).toHaveBeenNthCalledWith(2, "/api/v1/admin/financial/etl/schedule", expect.objectContaining({
      method: "POST", headers: expect.objectContaining({ "X-Admin-CSRF": "session-csrf" }),
      body: JSON.stringify({ time: "21:30", enabled: false }),
    }));
    expect(mock).toHaveBeenNthCalledWith(3, "/api/v1/admin/news/refresh", expect.objectContaining({
      method: "POST", headers: expect.objectContaining({ "X-Admin-CSRF": "session-csrf" }), body: "{}",
    }));
  });
  it("keeps unauthorized responses as errors for the login boundary",async()=>{
    vi.stubGlobal("fetch",vi.fn().mockResolvedValue(new Response('{"detail":"Cần đăng nhập"}',{status:401})));
    await expect(adminApi.status()).rejects.toBeInstanceOf(AdminApiError);
  });
});
