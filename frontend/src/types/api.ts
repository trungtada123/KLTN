export type QueryResponse = {
  trace_id: string;
  status: "success" | "partial" | "insufficient_evidence" | "error" | string;
  answer: string;
  claims: Array<Record<string, unknown>>;
  warnings: string[];
  dataset_snapshot_id: string;
};
