import type { AssetDetail, BacktestResult, MarketBar, MarketQuotes, MarketUniverse, PortfolioOverview, SsiAccount, SsiIndexResponse, SsiSession, SsiSecuritiesResponse, SsiQuotesResponse, SsiAssetResponse } from "../types/api";

import { apiBase } from "./apiBase";

async function get<T>(path: string): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    headers: { "X-User-ID": "demo-user" },
  });
  if (!response.ok) throw new Error(`Request failed with status ${response.status}`);
  return (await response.json()) as T;
}

export const marketApi = {
  startFcdataSession,
  ssiSecurities: (sessionId: string, board = "HOSE") => get<SsiSecuritiesResponse>(`/market/ssi/securities?session_id=${encodeURIComponent(sessionId)}&board=${encodeURIComponent(board)}`),
  ssiQuotes: (sessionId: string) => get<SsiQuotesResponse>(`/market/ssi/quotes?session_id=${encodeURIComponent(sessionId)}`),
  ssiAsset: (ticker: string, sessionId: string, days = 10000) => get<SsiAssetResponse>(`/market/ssi/asset/${encodeURIComponent(ticker)}?session_id=${encodeURIComponent(sessionId)}&days=${days}`),
  universe: () => get<MarketUniverse>("/market/universe"),
  quotes: () => get<MarketQuotes>("/market/quotes"),
  detail: (ticker: string) => get<AssetDetail>(`/market/${ticker}`),
  history: (ticker: string) => get<{ bars: MarketBar[] }>(`/market/${ticker}/history`),
  portfolio: () => get<PortfolioOverview>("/portfolio/overview"),
  ssiAccounts: (sessionId: string) => get<SsiAccount[]>(`/portfolio/ssi/accounts?session_id=${encodeURIComponent(sessionId)}`),
  ssiIndexes: (sessionId: string, board?: string) =>
    get<SsiIndexResponse>(`/market/ssi/indexes?session_id=${encodeURIComponent(sessionId)}${board ? `&board=${encodeURIComponent(board)}` : ""}`),
  ssiIndexSummary: (sessionId: string, options: { index?: string; board?: string; tradingDate?: string }) => {
    const params = new URLSearchParams({ session_id: sessionId });
    if (options.index) params.set("index", options.index);
    if (options.board) params.set("board", options.board);
    if (options.tradingDate) params.set("trading_date", options.tradingDate);
    return get<SsiIndexResponse>(`/market/ssi/index-summary?${params.toString()}`);
  },
  importSsiPortfolio: (sessionId: string, accountNo: string) =>
    post<{ portfolio_id: string; snapshot_id: string; inserted: boolean; holdings_seen: number }>(
      "/portfolio/import/ssi",
      { session_id: sessionId, account_no: accountNo },
    ),
  ssiOverview: (sessionId: string, accountNo: string) => post<PortfolioOverview>("/portfolio/ssi/overview", { session_id: sessionId, account_no: accountNo }),
  backtest: (body: { strategy_id: "BKT-0" | "BKT-1" | "BKT-2"; initial_cash: number }) =>
    post<BacktestResult>("/backtests", body),
};

async function post<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-User-ID": "demo-user" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(detail.detail ?? `Request failed with status ${response.status}`);
  }
  return (await response.json()) as T;
}

async function startFcdataSession(): Promise<SsiSession> {
  const key = "ssiFcdataSession";
  if (typeof window !== "undefined") {
    const raw = sessionStorage.getItem(key);
    if (raw) {
      try {
        const cached = JSON.parse(raw) as SsiSession;
        if (cached.session_id && Date.parse(cached.expires_at) > Date.now() + 30_000) return cached;
      } catch { sessionStorage.removeItem(key); }
    }
  }
  const created = await post<SsiSession>("/connections/ssi/fcdata/sessions", {});
  if (typeof window !== "undefined") sessionStorage.setItem(key, JSON.stringify(created));
  return created;
}
