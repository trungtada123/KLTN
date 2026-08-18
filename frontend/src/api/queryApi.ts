import type { QueryResponse } from "../types/api";

const apiBase = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";

export const queryApi = {
  async ask(question: string): Promise<QueryResponse> {
    const response = await fetch(`${apiBase}/query`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, channel: "web", options: { include_trace: true, top_k: 8 } }),
    });
    if (!response.ok) throw new Error(`Query failed with status ${response.status}`);
    return (await response.json()) as QueryResponse;
  },
};
