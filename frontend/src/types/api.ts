export type QueryResponse = {
  trace_id: string;
  status: "success" | "partial" | "insufficient_evidence" | "error" | string;
  answer: string;
  claims: QueryClaim[];
  warnings: string[];
  dataset_snapshot_id: string;
};

export type QueryClaim = {
  id?: string;
  ticker?: string;
  metric?: string;
  value?: unknown;
  available_at?: string;
  dataset_snapshot_id?: string;
  source?: string;
};

export type MarketBar = {
  ticker: string;
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  available_at: string;
};

export type MarketItem = {
  ticker: string;
  exchange: string;
  company_name: string;
  sector: string;
  price: number;
  change_pct: number;
  volume: number;
};

export type MarketUniverse = {
  provider: string;
  universe_version: string;
  items: MarketItem[];
};

export type SsiSession = { session_id: string; status: string; expires_at: string; attempts_remaining: number };
export type SsiSecurity = { ticker: string; exchange: string; company_name: string; sector: string };
export type SsiSecuritiesResponse = { provider: string; board: string; items: SsiSecurity[] };
export type SsiQuotesResponse = { provider: string; as_of: string; items: Array<{ ticker: string; price: number; change_pct: number; volume: number; trading_date: string }> };
export type SsiAssetResponse = {
  provider: string;
  ticker: string;
  history: Array<{ symbol: string; trading_date: string; open?: string; high?: string; low?: string; close?: string; volume?: string }>;
  technicals: { sma20: number | null; sma50: number | null; sma200: number | null; rsi14: number | null; macd: number | null; signal: number | null; return_1d: number | null; volatility20: number | null; return_period: number | null };
  latest?: MarketBar;
  change?: number | null;
  change_pct?: number | null;
  fundamentals: null;
  coverage: { price_history: string; realtime_quote: string; technicals: string; fundamentals: string; advanced: string };
  fundamentals_note: string;
  as_of: string;
};

export type MarketQuote = {
  ticker: string;
  event_time: string;
  price: number;
  volume: number;
  available_at: string;
  channel: string;
};

export type MarketQuotes = MarketUniverse & {
  channel: string;
  freshness: string;
  events: MarketQuote[];
};

export type AssetDetail = {
  provider: string;
  instrument: { ticker: string; exchange: string; company_name: string; sector: string; currency: string };
  latest: MarketBar;
  change: number;
  change_pct: number;
  technicals: { sma20: number | null; sma50: number | null; sma200: number | null; rsi14: number | null; macd: number | null; signal: number | null; return_1d: number | null; volatility20: number | null };
  fundamentals: { ticker: string; as_of: string; market_cap: number; pe: number; pb: number; eps: number; roe: number; dividend_yield: number };
};

export type Holding = {
  ticker: string;
  quantity: number;
  average_cost: number;
  market_price: number | null;
  market_value: number;
  unrealized_pnl: number | null;
  weight: number;
  block_quantity?: number | null;
  dividend_quantity?: number | null;
  buying_quantity?: number | null;
  bought_quantity?: number | null;
  selling_quantity?: number | null;
  sold_quantity?: number | null;
  t1_sell_quantity?: number | null;
  t2_sell_quantity?: number | null;
  sellable_quantity?: number | null;
  restricted_quantity?: number | null;
  mortgage_quantity?: number | null;
};

export type PortfolioOverview = {
  provider: string;
  account: string;
  requested_account?: string;
  resolved_account?: string | null;
  data_state?: "positions_available" | "empty_account";
  provider_fields?: { account_balance: boolean; positions: boolean; ppmmr: boolean };
  snapshot: { as_of: string; cash: number; investment_asset?: number | null; total_assets?: number | null; total_equity?: number | null; withdrawable?: number | null; total_debt?: number | null; on_hold_cash?: number | null; buy_t0?: number | null; buy_t1?: number | null; buy_t2?: number | null; sell_t0?: number | null; sell_t1?: number | null; sell_t2?: number | null; interest_loan?: number | null; overdue_fee_loan?: number | null; sell_unmatched?: number | null; buy_unmatched?: number | null; advanced_cash_t0?: number | null; advanced_cash_t1?: number | null; hold_subscription?: number | null; dividend?: number | null; bank_balance?: number | null; collateral_asset?: number | null; equity?: number | null; purchasing_power?: number | null; margin_ratio?: number | null; fees?: number | null; interest_ssi?: number | null; interest_spv?: number | null; loan_value?: number | null; liability_ssi?: number | null; ee?: number | null; ee_cash?: number | null; lmv_non_marginable?: number | null; ppmmr?: Record<string, number | string | null>; market_value: number; total_value: number; realized_pnl: number; unrealized_pnl: number; pnl_complete?: boolean; hhi: number; holdings: Holding[] };
  warnings: string[];
};

export type SsiAccount = { account_no: string; account_type: string | null };

export type SsiIndexResponse = {
  provider: string;
  board: string | null;
  index?: string | null;
  data: unknown;
};

export type BacktestTrade = { timestamp: string; ticker: string; side: "buy" | "sell"; quantity: number; price: number; notional: number; fee: number; tax: number };
export type BacktestResult = { strategy_id: "BKT-0" | "BKT-1" | "BKT-2"; config_hash: string; dataset_snapshot_id: string; start_at: string; end_at: string; initial_cash: number; final_equity: number; total_return: number; max_drawdown: number; benchmark?: { strategy_id: "BKT-0"; total_return: number; final_equity: number; excess_return: number } | null; trades: BacktestTrade[]; equity_curve: Array<{ timestamp: string; cash: number; market_value: number; equity: number; return_since_start: number }> };
