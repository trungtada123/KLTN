import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it } from "vitest";

import { AssetPage } from "../../src/features/asset/AssetPage";
import { FullMarketAssetPage } from "../../src/features/asset/FullMarketAssetPage";
import type { SsiAssetResponse } from "../../src/types/api";

const latestData: SsiAssetResponse = {
  provider: "ssi-fcdata",
  ticker: "FPT",
  history: ["2026-04-01", "2026-09-01", "2026-11-01", "2026-11-13"].map((trading_date) => ({
    symbol: "FPT", trading_date, open: "81000", high: "83000", low: "80000",
    close: "82000", volume: "1234",
  })),
  technicals: {
    sma20: null, sma50: null, sma200: null, rsi14: null, macd: null, signal: null,
    return_1d: null, volatility20: null, return_period: null,
  },
  fundamentals: null,
  coverage: {
    price_history: "SSI OHLCV", realtime_quote: "", technicals: "", fundamentals: "", advanced: "",
  },
  fundamentals_note: "",
  as_of: "2026-11-13T08:00:00Z",
};

function renderPage(url: string) {
  const client = new QueryClient();
  client.setQueryData(["ssi-fcdata-session"], { session_id: "fcdata-session" });
  client.setQueryData(["ssi-asset", "FPT", "fcdata-session"], latestData);
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <Routes><Route path="/asset/:ticker" element={<AssetPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("asset chart link range", () => {
  it.each([
    ["/asset/FPT?range=1m", "1M", 2],
    ["/asset/FPT?range=3m", "3M", 3],
    ["/asset/FPT?range=all", "Tất cả", 4],
    ["/asset/FPT", "1Y", 4],
    ["/asset/FPT?range=invalid", "1Y", 4],
  ])("renders the selected range from %s", (url, label, displayedSessions) => {
    const html = renderPage(url);
    expect(html).toContain(`aria-pressed="true">${label}</button>`);
    expect(html).toContain(`SSI FCData · ${displayedSessions} phiên hiển thị`);
  });

  it("uses the Telegram range on the full market page with a pinned snapshot", () => {
    const client = new QueryClient();
    const bars = latestData.history.map((bar) => ({
      ticker: bar.symbol, timestamp: bar.trading_date, available_at: bar.trading_date,
      open: 81000, high: 83000, low: 80000, close: 82000, volume: 1234,
    }));
    client.setQueryData(["market-full-history", "FPT"], {
      ticker: "FPT", company_name: "FPT", exchange: "HOSE", history_status: "ready", bars: bars.slice(-1), quote: {},
    });
    client.setQueryData(["snapshot-history", "market-check", "FPT"], {
      dataset_snapshot_id: "market-check", snapshot: { content_hash: "fixed-hash" }, bars,
    });
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/asset/FPT?range=3m&snapshot=market-check"]}>
          <Routes><Route path="/asset/:ticker" element={<FullMarketAssetPage />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(html).toContain('aria-pressed="true">3M</button>');
    expect(html).toContain("Phiên trên biểu đồ</dt><dd>3</dd>");
    expect(html).toContain("fixed-hash");
  });
});
