import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { marketApi } from "../../src/api/marketApi";
import { BacktestPage } from "../../src/features/backtest/BacktestPage";

afterEach(()=>vi.unstubAllGlobals());

function renderWith(snapshots: unknown[]) {
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  client.setQueryData(["market-snapshots"],{mode:"live",snapshots});
  return renderToStaticMarkup(<QueryClientProvider client={client}><MemoryRouter><BacktestPage/></MemoryRouter></QueryClientProvider>);
}

describe("immutable market snapshot selection",()=>{
  it("sends the selected snapshot rather than an implicit fixture",async()=>{
    const fetchMock=vi.fn().mockResolvedValue(new Response("{}",{status:200}));
    vi.stubGlobal("fetch",fetchMock);
    await marketApi.backtest({strategy_id:"BKT-0",initial_cash:100000000,dataset_snapshot_id:"market-ssi-v3-test"});
    expect(JSON.parse(fetchMock.mock.calls[0]?.[1]?.body as string)).toEqual({strategy_id:"BKT-0",initial_cash:100000000,dataset_snapshot_id:"market-ssi-v3-test"});
  });
  it("uses an encoded snapshot/ticker history path",async()=>{
    const fetchMock=vi.fn().mockResolvedValue(new Response("{}",{status:200}));
    vi.stubGlobal("fetch",fetchMock);
    await marketApi.snapshotHistory("snapshot/a","HPG");
    expect(fetchMock.mock.calls[0]?.[0]).toContain("/market/snapshots/snapshot%2Fa/history/HPG");
  });
  it("disables replay without a published snapshot",()=>{
    const html=renderWith([]);
    expect(html).toContain("Chưa có snapshot — cần chạy ETL");
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*class="concept-backtest-submit"/);
  });
  it("shows stored source coverage and links to the identical chart scope",()=>{
    const html=renderWith([{id:"market-ssi-test",label:"SSI đã lưu",data_kind:"stored",
      tickers:["HPG","FPT"],row_count:546,as_of:"2026-11-14T00:00:00Z"}]);
    expect(html).toContain("HPG, FPT");
    expect(html).toContain("546 dòng");
    expect(html).toContain("/asset/HPG?snapshot=market-ssi-test");
    expect(html).not.toContain("fixture-core-v0");
  });
});
