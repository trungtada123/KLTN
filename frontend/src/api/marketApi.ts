import type { AssetDetail, BacktestResult, MarketBar, MarketQuotes, MarketUniverse, PortfolioOverview, SsiAccount, SsiIndexResponse, SsiSession, SsiSecuritiesResponse, SsiQuotesResponse, SsiAssetResponse } from "../types/api";
import type { FullMarketHistory, FullMarketList, FullMarketStatus, MarketSnapshot } from "../types/api";

import { apiBase } from "./apiBase";
import { assertPrivateSessionCurrent, ensurePrivateSession, isPrivatePath } from "./privateSession";

class ApiRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const privateRequest = isPrivatePath(path);
  const privateSession = privateRequest ? await ensurePrivateSession() : null;
  const response = await fetch(`${apiBase}${path}`, {
    headers: privateRequest ? undefined : { "X-User-ID": "demo-user" },
    credentials: privateRequest ? "include" : "same-origin",
    signal,
  });
  if (privateSession) assertPrivateSessionCurrent(privateSession);
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new ApiRequestError(
      detail.detail ?? `Request failed with status ${response.status}`,
      response.status,
    );
  }
  const data = await response.json() as T;
  if (privateSession) assertPrivateSessionCurrent(privateSession);
  return data;
}

async function withTradingRefresh<T>(sessionId: string, request: () => Promise<T>, signal?: AbortSignal): Promise<T> {
  try {
    return await request();
  } catch (error) {
    if (!(error instanceof ApiRequestError) || error.status !== 401) throw error;
    await post<SsiSession>(
      `/connections/ssi/trading/sessions/${encodeURIComponent(sessionId)}/refresh`,
      {},
      signal,
    );
    return request();
  }
}

export const marketApi = {
  fullStatus: () => get<FullMarketStatus>("/market/full/status"),
  fullInstruments: (options: {search?:string;board?:string;offset?:number;limit?:number} = {}) => {
    const params=new URLSearchParams();
    if(options.search) params.set("search",options.search);
    if(options.board) params.set("board",options.board);
    params.set("offset",String(options.offset??0));params.set("limit",String(options.limit??50));
    return get<FullMarketList>(`/market/full/instruments?${params}`);
  },
  fullHistory: (ticker:string) => get<FullMarketHistory>(`/market/full/history/${encodeURIComponent(ticker)}`),
  snapshots: () => get<{mode: string; snapshots: MarketSnapshot[]}>("/market/snapshots"),
  snapshotHistory: (snapshotId: string, ticker: string) => get<{dataset_snapshot_id: string; ticker: string; snapshot: MarketSnapshot; bars: MarketBar[]}>(`/market/snapshots/${encodeURIComponent(snapshotId)}/history/${encodeURIComponent(ticker)}`),
  startFcdataSession: () => startFcdataSession(),
  ssiSecurities,
  ssiQuotes,
  ssiAsset,
  universe: () => get<MarketUniverse>("/market/universe"),
  quotes: () => get<MarketQuotes>("/market/quotes"),
  detail: (ticker: string) => get<AssetDetail>(`/market/${ticker}`),
  history: (ticker: string) => get<{ bars: MarketBar[] }>(`/market/${ticker}/history`),
  portfolio: () => get<PortfolioOverview>("/portfolio/overview"),
  ssiAccounts: (sessionId: string) => withTradingRefresh(
    sessionId,
    () => get<SsiAccount[]>(`/portfolio/ssi/accounts?session_id=${encodeURIComponent(sessionId)}`),
  ),
  ssiIndexes: (sessionId: string, board?: string) =>
    get<SsiIndexResponse>(`/market/ssi/indexes?session_id=${encodeURIComponent(sessionId)}${board ? `&board=${encodeURIComponent(board)}` : ""}`),
  ssiIndexSummary: (sessionId: string, options: { index?: string; board?: string; tradingDate?: string }) => {
    const params = new URLSearchParams({ session_id: sessionId });
    if (options.index) params.set("index", options.index);
    if (options.board) params.set("board", options.board);
    if (options.tradingDate) params.set("trading_date", options.tradingDate);
    return get<SsiIndexResponse>(`/market/ssi/index-summary?${params.toString()}`);
  },
  importSsiPortfolio: (sessionId: string, accountNo: string) => withTradingRefresh(
    sessionId,
    () => post<{ portfolio_id: string; snapshot_id: string; inserted: boolean; holdings_seen: number }>(
      "/portfolio/import/ssi",
      { session_id: sessionId, account_no: accountNo },
    ),
  ),
  ssiOverview: (sessionId: string, accountNo: string, signal?: AbortSignal) => withTradingRefresh(
    sessionId,
    () => post<PortfolioOverview>(
      "/portfolio/ssi/overview",
      { session_id: sessionId, account_no: accountNo },
      signal,
    ),
    signal,
  ),
  backtest: (body: { strategy_id: "BKT-0" | "BKT-1" | "BKT-2"; initial_cash: number; dataset_snapshot_id?: string; tickers?: string[] }) =>
    post<BacktestResult>("/backtests", body),
};

function ssiSecurities(sessionId: string, board = "HOSE"): Promise<SsiSecuritiesResponse> {
  return fcdataGet(sessionId, (id) => `/market/ssi/securities?session_id=${encodeURIComponent(id)}&board=${encodeURIComponent(board)}`);
}

function ssiQuotes(sessionId: string): Promise<SsiQuotesResponse> {
  return fcdataGet(sessionId, (id) => `/market/ssi/quotes?session_id=${encodeURIComponent(id)}`);
}

// SSI's securitiesSummary/OHLC entitlement currently rejects very large
// ranges. 1000 calendar days still gives several years of trading sessions
// while keeping the chart request fast and reliable.
function ssiAsset(ticker: string, sessionId: string, days = 1000): Promise<SsiAssetResponse> {
  return fcdataGet(sessionId, (id) => `/market/ssi/asset/${encodeURIComponent(ticker)}?session_id=${encodeURIComponent(id)}&days=${days}`);
}

async function post<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const privateRequest = isPrivatePath(path);
  const privateSession = privateRequest ? await ensurePrivateSession() : null;
  const response = await fetch(`${apiBase}${path}`, {
    method: "POST",
    headers: privateRequest ? { "Content-Type": "application/json" } : { "Content-Type": "application/json", "X-User-ID": "demo-user" },
    credentials: privateRequest ? "include" : "same-origin",
    body: JSON.stringify(body),
    signal,
  });
  if (privateSession) assertPrivateSessionCurrent(privateSession);
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new ApiRequestError(
      detail.detail ?? `Request failed with status ${response.status}`,
      response.status,
    );
  }
  const data = await response.json() as T;
  if (privateSession) assertPrivateSessionCurrent(privateSession);
  return data;
}

async function fcdataGet<T>(sessionId: string, path: (id: string) => string): Promise<T> {
  let activeSessionId = sessionId;
  if (typeof window !== "undefined") {
    try {
      const cached = JSON.parse(sessionStorage.getItem("ssiFcdataSession") ?? "null") as SsiSession | null;
      if (cached?.session_id && Date.parse(cached.expires_at) > Date.now()) activeSessionId = cached.session_id;
    } catch {
      // Ignore malformed browser cache and use the query's session id.
    }
  }
  try {
    return await get<T>(path(activeSessionId));
  } catch (error) {
    if (!(error instanceof ApiRequestError) || error.status !== 401) throw error;
    // FCData sessions are short-lived and have no browser refresh endpoint.
    // Obtain a new server-side token and retry the original request once.
    const renewed = await startFcdataSession(true);
    return get<T>(path(renewed.session_id));
  }
}

async function startFcdataSession(force = false): Promise<SsiSession> {
  const key = "ssiFcdataSession";
  if (typeof window !== "undefined") {
    const raw = sessionStorage.getItem(key);
    if (raw && !force) {
      try {
        const cached = JSON.parse(raw) as SsiSession;
        if (cached.session_id && Date.parse(cached.expires_at) > Date.now() + 30_000) return cached;
      } catch { sessionStorage.removeItem(key); }
    }
    if (force) sessionStorage.removeItem(key);
  }
  const created = await post<SsiSession>("/connections/ssi/fcdata/sessions", {});
  if (typeof window !== "undefined") sessionStorage.setItem(key, JSON.stringify(created));
  return created;
}
