import type { FullMarketStatus, MarketEtlRun, MarketSnapshot, MarketBar } from "../../../frontend/src/types/api";
const apiBase = "/api/v1";

export class AdminApiError extends Error {
  constructor(message: string, public status: number) { super(message); }
}
export type AdminSession = {username:string;csrf_token:string;expires_at:string;idle_minutes:number};
export type AdminCheckpoint = {ticker:string;exchange:string;status:string;rows:number;last_success_at:string|null;next_retry_at:string|null;error_code:string|null;rejected_count:number};
export type AdminAudit = {id:string;created_at:string;actor:string|null;action:string;outcome:string;targets:string[];
  execution?: { status: string; outcome: string | null; completed_at: string | null } | null};
type Observation = { status: string; observed_at: string | null };
type FinancialWorker = Observation & { startup_status: string | null; source?: string | null };
export type AdminNewsObservation = Observation & { last_status: string | null; last_success_at: string | null;
  checked_count: number | null; success_count: number | null; error_code: string | null };
export type AdminFinancialScope = "" | "separate" | "consolidated" | "combined" | "unknown";
export type AdminFinancialCatalog = {
  observed_at: string;
  catalog_status: string;
  worker: FinancialWorker;
  release: { manifest_sha256: string; exact_index_sha256: string | null; index_state: string; document_count: number } | null;
  update: { observed_at: string; status: string; verified_count: number | null; error_count: number | null;
    served_manifest?: string | null } | null;
  items: {
    document_id: string; ticker: string | null; title: string; period: string | null;
    period_end: string | null; scope: string | null; provenance: string; sha256: string;
    current: boolean; index_state: string; pdf_url: string | null;
  }[];
  total: number; offset: number; limit: number;
};
export type AdminFinancialSchedule = {
  enabled: boolean; time: string; timezone: "Asia/Ho_Chi_Minh"; next_run_at: string | null;
  scan_only: boolean | null;
};
export type AdminFinancialEvidence = Partial<Record<"company" | "period" | "scope", {
  value: string; page: number | null;
}>>;
export type AdminFinancialEtlReport = {
  ticker: string; observed_at: string | null; sha256?: string | null;
  title?: string | null; reason?: string | null; source_url?: string | null; pdf_url?: string | null;
  identity_evidence?: AdminFinancialEvidence;
  identity_source?: "cafef_disclosure";
  verified_period?: { frequency: "quarterly" | "semiannual" | "annual"; year: number; quarter: number | null };
};
type AdminEtlReports<Item = AdminFinancialEtlReport> = { count: number | null; items: Item[] };
export type AdminFinancialEtl = {
  configured: boolean;
  runner: "ready" | "offline" | "unconfirmed";
  last_polled_at?: string | null;
  schedule: AdminFinancialSchedule | null;
  latest_run: { state: string; at: string | null; source?: "deployment" | "direct" | "receipt" } | null;
  latest_result?: string | null;
  latest_result_at?: string | null;
  last_collection?: { tickers: string[]; complete: boolean | null; new_jobs: number | null; scan_only: boolean } | null;
  ready_for_processing?: number | null;
  pending_review: AdminEtlReports;
  ready_reports?: AdminEtlReports;
  already_in_catalog?: AdminEtlReports<AdminFinancialEtlReport & { matched_catalog: "serving" | "approved" }>;
  active_scan: { id: string; state: string } | null;
  can_scan: boolean;
  can_edit_schedule: boolean;
};
export type AdminRssWorker = {
  status: "idle" | "running" | "unavailable";
  heartbeat_at: string | null;
  interval_seconds: number | null;
  next_due_at: string | null;
  request: {
    id: string; status: string; queued_at: string; started_at: string | null;
    completed_at: string | null; outcome: string | null;
  } | null;
};
export type AdminNewsSources = {
  observed_at: string;
  sources: { source_id: string; name: string; article_count: number;
    latest_ingested_at: string | null; latest_published_at: string | null;
    rss_configured?: boolean; rss_scheduled?: boolean; rss_worker?: AdminNewsObservation; live_rss?: AdminNewsObservation }[];
  total: number;
  rss: Observation & { cycle_id: string | null; completed_at: string | null; next_due_at: string | null;
    new_urls: number | null; new_versions: number | null; ingested_count: number | null;
    rejected_articles: number | null; warning_codes: string[]; dataset_snapshot_id: string | null };
  web_search: Observation;
  web_search_providers?: (AdminNewsObservation & { provider: string })[];
};
export type AdminServiceStatus = {
  checked_at: string;
  ssi: {
    history: Observation & { snapshot_id: string | null; as_of: string | null; closed_session?: string | null };
    realtime: Observation & { stream_state: string | null; last_trade_at: string | null };
  };
  financial: FinancialWorker;
  prefect: Pick<AdminFinancialEtl, "configured" | "runner" | "last_polled_at" | "schedule" | "latest_run">;
  telegram: Observation & { active_updates: number | null; failed_updates: number | null };
  rss: Pick<AdminRssWorker, "status" | "heartbeat_at" | "interval_seconds" | "next_due_at">;
  gemini: Observation & { configured: boolean | null; model: string | null; fallback_model: string | null;
    config_observed_at: string | null;
    stages: (Observation & { stage: string; last_status: string | null; error_code: string | null;
      http_status: number | null; model: string | null })[] };
};
async function request<T>(path:string,init:RequestInit={}):Promise<T> {
  const response = await fetch(`${apiBase}/admin${path}`,{...init,credentials:"same-origin",cache:"no-store"});
  if(!response.ok) {
    const body = await response.json().catch(()=>({}));
    throw new AdminApiError(typeof body.detail==="string"?body.detail:"Không thực hiện được yêu cầu quản trị.",response.status);
  }
  return response.status===204?undefined as T:response.json() as Promise<T>;
}
function mutate<T>(path:string,body:unknown,csrf?:string) {
  return request<T>(path,{method:"POST",headers:{"Content-Type":"application/json",...(csrf?{"X-Admin-CSRF":csrf}:{})},body:JSON.stringify(body)});
}
export const adminApi = {
  access:()=>request<{configured:boolean}>("/access"),
  session:()=>request<AdminSession>("/session"),
  login:(username:string,password:string)=>mutate<AdminSession>("/login",{username,password}),
  logout:(csrf:string)=>mutate<void>("/logout",{},csrf),
  status:()=>request<{market:FullMarketStatus;ssi?:AdminServiceStatus["ssi"];policy:{history_start:string;requests_per_second:number;concurrency:number;quote_retention_days:number;scope:string}}>("/market/status"),
  checkpoints:(status:string,offset:number)=>request<{items:AdminCheckpoint[];total:number}>(`/market/checkpoints?status=${encodeURIComponent(status)}&offset=${offset}&limit=50`),
  retry:(tickers:string[],csrf:string)=>mutate<{queued:string[];skipped:string[];message:string}>("/market/retry",{tickers},csrf),
  audit:()=>request<{events:AdminAudit[]}>("/audit"),
  snapshots:()=>request<{mode:string;snapshots:MarketSnapshot[]}>("/market/snapshots"),
  etlRuns:()=>request<{scope:string;runs:MarketEtlRun[]}>("/market/etl-runs"),
  snapshotHistory:(id:string,ticker:string)=>request<{dataset_snapshot_id:string;ticker:string;snapshot:MarketSnapshot;bars:MarketBar[]}>(`/market/snapshots/${encodeURIComponent(id)}/history/${encodeURIComponent(ticker)}`),
  financialCatalog: (filters: { ticker: string; period: string; scope: AdminFinancialScope }, offset: number) => {
    const params = new URLSearchParams({ offset: String(offset), limit: "25" });
    for (const [key, value] of Object.entries(filters)) if (value.trim()) params.set(key, value.trim());
    return request<AdminFinancialCatalog>(`/financial/catalog?${params}`);
  },
  newsSources: (offset: number) => request<AdminNewsSources>(`/news/sources?offset=${offset}&limit=25`),
  rssWorker: () => request<AdminRssWorker>("/news/refresh"),
  refreshRss: (csrf: string) => mutate<{status: "queued" | "running";request_id: string | null;duplicate: boolean}>("/news/refresh", {}, csrf),
  financialEtl: () => request<AdminFinancialEtl>("/financial/etl"),
  scanFinancial: (csrf: string) => mutate<{id: string;state: string;queued: boolean}>("/financial/etl/scan", {}, csrf),
  updateFinancialSchedule: (schedule: Pick<AdminFinancialSchedule, "time" | "enabled">, csrf: string) =>
    mutate<AdminFinancialSchedule>("/financial/etl/schedule", schedule, csrf),
  services: () => request<AdminServiceStatus>("/services/status"),
};
