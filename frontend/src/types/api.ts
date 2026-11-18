import type { FinancialReportTurn } from "../api/financialReportsApi";

export type QueryResponse = {
  trace_id: string;
  status: "success" | "partial" | "insufficient_evidence" | "error" | string;
  answer: string;
  claims: QueryClaim[];
  warnings: string[];
  dataset_snapshot_id: string;
  conversation_id?: string;
  turn_id?: string;
  financial?: FinancialReportTurn | null;
  owner_scoped?: boolean;
  query_plan?: Record<string, unknown>;
  sections?: QuerySection[];
  synthesis?: { answer: string; source_refs: string[] } | null;
  financial_summary?: { answer: string; mode: "ai" | "fallback"; elapsed_ms: number; task_ids?: string[] } | null;
  clarification?: PlanClarification | null;
};

export type PlanFollowup = { turn_id: string; option_index: number };
export type PlanClarification = {
  question: string;
  fields: string[];
  task_ids?: string[];
  options: Array<{ label: string; value: string }>;
  supported_option_indices?: number[];
};
type FinancialCellProof = { kind: string; source_id: string };
export type QuerySection = {
  task_id: string;
  service: "market" | "news" | "financial" | "general";
  status: string;
  reason?: string;
  answer: string;
  claims: QueryClaim[];
  warnings: string[];
  dataset_snapshot_id?: string;
  financial?: FinancialReportTurn;
  source_turns?: FinancialReportTurn[];
  financial_stop?: FinancialStop;
  financial_alternative?: { title: string; period_end: string; document_id: string; question: string };
  calculation?: Record<string, unknown>;
  verified_numeric?: FinancialCellProof;
  verified_numerics?: FinancialCellProof[];
  publication_validation?: { valid: boolean; source_ids?: string[] };
  comparison_proof?: {
    reason_source_id: string;
    adjustment_source_id: string;
    bases: { basis: string; cell_source_ids: string[] }[];
  };
  sql_trace?: Record<string, unknown>;
};

export type FinancialStop = "report_missing" | "report_unresolved" | "pdf_unavailable" | "insufficient_evidence"
  | "analysis_unavailable" | "draft_unverified";

export type ConversationSummary = {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
};

export type ConversationListResponse = {
  conversations: ConversationSummary[];
  offset: number;
  limit: number;
  total: number;
  has_more: boolean;
};

export type ConversationTurn = {
  id: string;
  question: string;
  resolved_question?: string | null;
  status: "accepted" | "running" | "success" | "partial" | "error" | "cancelled" | string;
  started_at?: string | null;
  finished_at?: string | null;
  response?: QueryResponse | null;
  error?: string | null;
  request_context?: Record<string, unknown> | null;
  request_options?: Record<string, unknown> | null;
  dataset_snapshot_id?: string | null;
};

export type ConversationDetail = ConversationSummary & {
  turns: ConversationTurn[];
  turns_offset: number;
  turns_limit: number;
  turns_total: number;
  turns_has_more: boolean;
};

export type NewsEvidence = {
  source_document_id?: string; source?: string; source_type?: string; url?: string; source_url?: string;
  canonical_url?: string; quote?: string; char_start?: number; char_end?: number;
  source_hash?: string; content_hash?: string; published_at?: string | null; available_at?: string | null;
};

export type QueryProgressEvent = {
  sequence: number;
  stage: "routing" | "news_storage" | "news_discovery" | "news_verification" | "market" | "financial" | "synthesis" | "trace";
  state: "running" | "completed" | "warning";
  label: string;
  detail?: string;
  agents?: string[];
  counts?: { articles?: number; claims?: number; documents?: number };
  elapsed_ms: number;
};

export type NewsLibraryArticle = {
  id: string;
  title: string;
  source: string;
  url?: string | null;
  published_at?: string | null;
  updated_at?: string | null;
  available_at?: string | null;
  version_count: number;
  tickers: string[];
};

export type NewsLibraryResponse = {
  total_articles: number;
  total_versions: number;
  filtered_articles?: number;
  latest_published_at?: string | null;
  available_tickers?: string[];
  items: NewsLibraryArticle[];
  storage: string;
  content_policy: string;
};

export type QueryClaim = {
  id?: string;
  ticker?: string;
  metric?: string;
  claim_type?: string; statement?: string; support_status?: string;
  source_url?: string; published_at?: string | null; event_at?: string | null;
  effective_from?: string | null; effective_to?: string | null;
  evidence?: NewsEvidence[]; evidence_ids?: string[];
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
export type SsiQuotesResponse = { provider: string; as_of: string; items: Array<{ ticker: string; price: number; change_pct: number | null; volume: number; trading_date: string; event_at?: string; available_at?: string; channel?: string }> };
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

export type PortfolioValue = number | string | null;

export type Holding = {
  ticker: string;
  quantity: PortfolioValue;
  average_cost: PortfolioValue;
  market_price: PortfolioValue;
  market_value: PortfolioValue;
  provider_market_value?: PortfolioValue;
  unrealized_pnl: PortfolioValue;
  weight: PortfolioValue;
  price_source?: string | null;
  price_as_of?: string | null;
  price_trading_date?: string | null;
  price_observed_at?: string | null;
  block_quantity?: PortfolioValue;
  dividend_quantity?: PortfolioValue;
  buying_quantity?: PortfolioValue;
  bought_quantity?: PortfolioValue;
  selling_quantity?: PortfolioValue;
  sold_quantity?: PortfolioValue;
  t1_sell_quantity?: PortfolioValue;
  t2_sell_quantity?: PortfolioValue;
  sellable_quantity?: PortfolioValue;
  restricted_quantity?: PortfolioValue;
  mortgage_quantity?: PortfolioValue;
};

export type PortfolioReconciliation = {
  calculated_minus_reported_market_value?: PortfolioValue;
  calculated_minus_reported_total_equity?: PortfolioValue;
};

export type SsiDerivativePosition = {
  symbol?: string | null;
  long?: PortfolioValue;
  short?: PortfolioValue;
  net?: PortfolioValue;
  bidAvgPrice?: PortfolioValue;
  askAvgPrice?: PortfolioValue;
  tradePrice?: PortfolioValue;
  tradingPL?: PortfolioValue;
  floatingPL?: PortfolioValue;
};

export type SsiDerivativeSnapshot = {
  balance: Record<string, PortfolioValue>;
  ppmmr: Record<string, PortfolioValue>;
  open_positions: SsiDerivativePosition[];
  close_positions: SsiDerivativePosition[];
  balance_available: boolean;
  positions_available: boolean;
  ppmmr_available: boolean;
  valuation_available: boolean;
  valuation_limitations: string[];
  position_scope?: string;
  field_provenance?: Record<string, string | null>;
};

export type PortfolioSnapshot = {
  as_of: string;
  collected_at?: string | null;
  provider_received_at?: Record<string, string | null> | null;
  cash: PortfolioValue;
  investment_asset?: PortfolioValue;
  total_assets?: PortfolioValue;
  total_equity?: PortfolioValue;
  withdrawable?: PortfolioValue;
  total_debt?: PortfolioValue;
  on_hold_cash?: PortfolioValue;
  buy_t0?: PortfolioValue;
  buy_t1?: PortfolioValue;
  buy_t2?: PortfolioValue;
  sell_t0?: PortfolioValue;
  sell_t1?: PortfolioValue;
  sell_t2?: PortfolioValue;
  interest_loan?: PortfolioValue;
  overdue_fee_loan?: PortfolioValue;
  sell_unmatched?: PortfolioValue;
  buy_unmatched?: PortfolioValue;
  advanced_cash_t0?: PortfolioValue;
  advanced_cash_t1?: PortfolioValue;
  hold_subscription?: PortfolioValue;
  dividend?: PortfolioValue;
  bank_balance?: PortfolioValue;
  collateral_asset?: PortfolioValue;
  equity?: PortfolioValue;
  purchasing_power?: PortfolioValue;
  margin_ratio?: PortfolioValue;
  fees?: PortfolioValue;
  interest_ssi?: PortfolioValue;
  interest_spv?: PortfolioValue;
  loan_value?: PortfolioValue;
  liability_ssi?: PortfolioValue;
  ee?: PortfolioValue;
  ee_cash?: PortfolioValue;
  lmv_non_marginable?: PortfolioValue;
  ppmmr?: Record<string, number | string | null>;
  reported_market_value?: PortfolioValue;
  priced_market_value?: PortfolioValue;
  market_value: PortfolioValue;
  total_value: PortfolioValue;
  total_value_source?: "ssi-ppmmr-total-equity" | "ssi-account-balance-total-equity" | "provider-total-equity" | "calculated-net-value" | null;
  calculated_net_value?: PortfolioValue;
  realized_pnl: PortfolioValue;
  unrealized_pnl: PortfolioValue;
  valuation_complete?: boolean;
  pnl_complete?: boolean;
  valuation_kind?: string | null;
  valuation_units_status?: string | null;
  valuation_assumptions?: string[] | null;
  hhi: PortfolioValue;
  weight_basis?: string | null;
  holdings: Holding[];
  reconciliation?: PortfolioReconciliation;
  field_provenance?: Record<string, string | null>;
  derivative?: SsiDerivativeSnapshot | null;
};

export type PortfolioOverview = {
  provider: string;
  account: string;
  requested_account?: string;
  resolved_account?: string | null;
  account_type?: string | null;
  data_state?: "positions_available" | "empty_account" | "derivative_account";
  provider_fields?: { account_balance: boolean; positions: boolean; ppmmr: boolean };
  snapshot: PortfolioSnapshot;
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
