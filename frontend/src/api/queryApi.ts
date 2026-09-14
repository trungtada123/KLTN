import type { QueryResponse } from "../types/api";

import { apiBase } from "./apiBase";

export const queryApi = {
  async geminiStatus(): Promise<{ enabled: boolean; model: string; requests_per_minute: number; requests_per_day: number }> {
    const response = await fetch(`${apiBase}/query/gemini/status`);
    if (!response.ok) throw new Error(`Gemini status failed with status ${response.status}`);
    return (await response.json()) as { enabled: boolean; model: string; requests_per_minute: number; requests_per_day: number };
  },
  async ask(question: string): Promise<QueryResponse> {
    const response = await fetch(`${apiBase}/query`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, channel: "web", options: { include_trace: true, top_k: 8 } }),
    });
    if (!response.ok) throw new Error(`Query failed with status ${response.status}`);
    return (await response.json()) as QueryResponse;
  },
  async trace(traceId: string): Promise<QueryResponse> {
    const response = await fetch(`${apiBase}/traces/${encodeURIComponent(traceId)}`);
    if (!response.ok) throw new Error(`Trace failed with status ${response.status}`);
    return (await response.json()) as QueryResponse;
  },
};
