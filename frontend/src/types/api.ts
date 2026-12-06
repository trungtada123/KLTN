import type { FinancialReportTurn } from "../api/financialReportsApi";

export type MarketSnapshot = {
  asset_scope?:'stocks_only'|'mixed_assets';
  scope?: string; expected_count?: number; no_data_symbols?: string[];
  rejected_count?:number; quality_warning_symbols?:string[];
  id: string; label: string; data_kind: string; providers: string[]; tickers: string[];
  content_hash: string | null; as_of: string; row_count: number | null;
  coverage: Array<{ticker: string; rows: number; start: string; end: string}>;
  replay_policy?: string; replay_notice?: string;
};

export type FullMarketStatus = {
  enabled: boolean; phase: string; worker_running: boolean; leader_lock_held: boolean;
  expected_count?: number; ready_count?: number; no_data_count?: number; failed_count?: number;
  pending_count?: number; cycle_pending?: number; cycle_finished?: number; history_rows?: number;
  stream_state?: string;
  last_trade_at?: string; snapshot_id?: string; reason?: string;
  error_code?: string; boards?: Record<string,number>; heartbeat_at?: string;
  discovery_state?: "verified" | "limited";
  discovery_untyped_boards?: string[];
  discovery_basis?: "daily_master" | "board_list"; universe_published_at?: string;
  quote_sampling?: string; stream_gaps?: number; rest?: Record<string,number>;
  last_trade_age_seconds?:number|null;quote_queue_to_db_max_ms?:number;quote_flush_duration_ms?:number;
};
export type FullMarketItem = {
  ticker: string; exchange: string; company_name: string; sector: string; asset_type: string;
  history_status: string; history_rows: number; history_end: string | null; error_code: string | null;
  rejected_count?:number;
  price: number | null; volume: number | null; event_time: string | null;
  available_at: string | null; channel: string | null; change_pct: number | null;
  change_reference_pct: number | null;
};
export type FullMarketList = {items: FullMarketItem[]; total: number; offset:number;limit:number;universe_id:string|null};
export type FullMarketHistory = {ticker:string;company_name:string;exchange:string;asset_type:string;
  history_status:string;error_code:string|null;last_success_at:string|null;revision_id:string|null;
  quality?:{rejected_count?:number;status?:string;reason?:string};
  quote:Pick<FullMarketItem,'price'|'volume'|'event_time'|'available_at'|'channel'|'change_pct'|'change_reference_pct'> & {
    reference_price: number | null; previous_close: number | null; previous_close_date: string | null;
    change_previous_close_pct: number | null;
  };
  bars:MarketBar[];technicals:Record<string,number|null>|null;technical_as_of:string|null;note:string;
  technical_version:string|null;
  liquidity_20:{trading_date:string;session_volume:number;average_previous_20:number;relative_volume:number|null}|null;
};
export type MarketEtlRun = {
  id: string; provider: string; status: string; started_at: string; finished_at: string | null;
  requested_start: string; requested_end: string; requested_tickers: string[];
  received_count: number; accepted_count: number; rejected_count: number; duplicate_count: number;
  bars_inserted: number; snapshot_id: string | null; revision_id: string | null; error_code: string | null;
  quality: Record<string, {status: string; reason: string | null; received_count: number; accepted_count: number; rejected_count: number}>;
};

export type QueryResponse = {
  portfolio?: {
    insight?: string;
    model?: string;
    plan?: {
      scope: "all" | "top" | "ticker";
      intents: string[];
      news_days: number;
      market_metric?: string;
      financial_metric?: string;
    };
    status: "complete" | "partial" | "clarify" | "source_limited" | "unavailable";
    answer: string;
    source?: "live" | "saved";
    as_of?: string;
    notice?: string;
    news?: {
      status: "ready" | "empty" | "unavailable";
      holding_count?: number;
      reviewed_count?: number;
      window_start?: string;
      window_end?: string;
      items: Array<{
        title: string;
        url: string;
        source: string;
        published_at: string;
        tickers: string[];
        evidence?: string;
      }>;
    };
  };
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
  synthesis?: { answer: string; source_refs: string[]; market_conclusion?: string | null } | null;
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
  title?: string;
  source_status?: "not_queried" | "insufficient" | "verified";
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
  market_query?: {
    columns: Array<{ name: string; description: string; unit: string; kind: "number" | "date" | "text" | "boolean" }>;
    rows: Array<Record<string, unknown>>;
    row_count: number;
    interpretation: string;
    conclusion?: string;
    narrative?: string | null;
    assumptions: string[];
    verification: string;
    source_context?: { history_snapshot_id?: string; history_as_of: string; observation_as_of: string; observations_immutable: boolean };
  };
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
  stage: "routing" | "general" | "news_storage" | "news_discovery" | "news_verification" | "market" | "financial" | "synthesis" | "trace"
    | "portfolio_plan" | "portfolio" | "portfolio_news" | "portfolio_synthesis";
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
  freshness: string | null;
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
