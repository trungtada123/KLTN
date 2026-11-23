import { apiBase } from "./apiBase";
import { assertPrivateSessionCurrent, ensurePrivateSession } from "./privateSession";
import type { Holding, PortfolioOverview, PortfolioValue } from "../types/api";

export type SampleCase = "complete" | "missing_price" | "missing_cost" | "empty" | "negative_cash";
export type PortfolioAnalysisSource =
  | { source: "sample"; sample_case: SampleCase }
  | { source: "live"; session_id: string; account_no: string }
  | { source: "saved"; account_no?: string; portfolio_id?: string; as_of?: string };

export type PortfolioAnalysis = {
  status: string;
  valuation_units_status: string;
  valuation_complete: boolean;
  pnl_complete: boolean;
  market_value: PortfolioValue;
  priced_market_value: PortfolioValue;
  unrealized_pnl: PortfolioValue;
  hhi_points: PortfolioValue;
  top_holding: Holding | null;
  top_gain: Holding | null;
  top_loss: Holding | null;
  missing_prices: string[];
  missing_costs: string[];
  missing_quantities: string[];
  notes: string[];
};

export type PortfolioScenario = {
  status: string;
  ticker?: string;
  change_percent?: PortfolioValue;
  position_value?: PortfolioValue;
  change_value?: PortfolioValue;
  portfolio_change_percent?: PortfolioValue;
  new_market_value?: PortfolioValue;
  assumptions?: string[];
  notes?: string[];
};

export type PortfolioAnalysisResponse = {
  overview: PortfolioOverview;
  analysis: PortfolioAnalysis;
  answer: string;
  interpretation?: {
    status: string;
    intents: string[];
    ticker?: string | null;
    change_percent?: PortfolioValue;
    clarification?: string | null;
    source?: string;
  } | null;
  scenario?: PortfolioScenario | null;
  news?: {
    status: string;
    checked_at?: string;
    message?: string;
    items: Array<{ ticker: string; title: string; url: string; published_at: string | null; source: string }>;
    missing_tickers?: string[];
    window_start?: string;
    window_end?: string;
  } | null;
};

async function request<T>(path: string, init: RequestInit, signal?: AbortSignal): Promise<T> {
  const session = await ensurePrivateSession();
  if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    credentials: "include",
    signal,
    headers: { "Content-Type": "application/json", ...init.headers },
  });
  assertPrivateSessionCurrent(session);
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: unknown } | null;
    throw new Error(typeof body?.detail === "string" ? body.detail : "Chưa phân tích được danh mục. Hãy thử lại.");
  }
  const data = await response.json() as T;
  assertPrivateSessionCurrent(session);
  return data;
}

export const portfolioAnalysisApi = {
  sample: (sampleCase: SampleCase, signal?: AbortSignal) => request<PortfolioOverview>(
    `/portfolio/sample?case=${encodeURIComponent(sampleCase)}`, { method: "GET" }, signal,
  ),
  analyze: (
    source: PortfolioAnalysisSource,
    input: { question?: string; scenario?: { ticker: string; change_percent: string }; include_news?: boolean; previous_intent?: NonNullable<PortfolioAnalysisResponse["interpretation"]> } = {},
    signal?: AbortSignal,
  ) => request<PortfolioAnalysisResponse>(
    "/portfolio/analysis", { method: "POST", body: JSON.stringify({ ...source, ...input }) }, signal,
  ),
};
