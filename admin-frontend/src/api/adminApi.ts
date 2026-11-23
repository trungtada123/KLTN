import type { FullMarketStatus, MarketEtlRun, MarketSnapshot, MarketBar } from "../../../frontend/src/types/api";
const apiBase = "/api/v1";

export class AdminApiError extends Error {
  constructor(message: string, public status: number) { super(message); }
}
export type AdminSession = {username:string;csrf_token:string;expires_at:string;idle_minutes:number};
export type AdminCheckpoint = {ticker:string;exchange:string;status:string;rows:number;last_success_at:string|null;next_retry_at:string|null;error_code:string|null;rejected_count:number};
export type AdminAudit = {id:string;created_at:string;actor:string|null;action:string;outcome:string;targets:string[]};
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
  status:()=>request<{market:FullMarketStatus;policy:{history_days:number;requests_per_second:number;concurrency:number;quote_retention_days:number;scope:string}}>("/market/status"),
  checkpoints:(status:string,offset:number)=>request<{items:AdminCheckpoint[];total:number}>(`/market/checkpoints?status=${encodeURIComponent(status)}&offset=${offset}&limit=50`),
  retry:(tickers:string[],csrf:string)=>mutate<{queued:string[];skipped:string[];message:string}>("/market/retry",{tickers},csrf),
  audit:()=>request<{events:AdminAudit[]}>("/audit"),
  snapshots:()=>request<{mode:string;snapshots:MarketSnapshot[]}>("/market/snapshots"),
  etlRuns:()=>request<{scope:string;runs:MarketEtlRun[]}>("/market/etl-runs"),
  snapshotHistory:(id:string,ticker:string)=>request<{dataset_snapshot_id:string;ticker:string;snapshot:MarketSnapshot;bars:MarketBar[]}>(`/market/snapshots/${encodeURIComponent(id)}/history/${encodeURIComponent(ticker)}`),
};
