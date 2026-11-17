import type { MarketSnapshot } from "../../types/api";

// Prefer the thesis pilot when available. Other published scopes stay selectable.
export function preferredMarketSnapshot(snapshots: MarketSnapshot[] = []) {
  const pilot = ["HPG", "FPT", "TCB", "ACB", "VCB"];
  return snapshots.find(s=>s.scope === "full_market" && s.data_kind !== "fixture")
    ?? snapshots.find(s=>s.data_kind !== "fixture" && s.tickers.length === pilot.length && pilot.every(t=>s.tickers.includes(t)))
    ?? snapshots[0];
}
