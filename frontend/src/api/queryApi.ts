import type { NewsLibraryResponse, PlanFollowup, QueryProgressEvent, QueryResponse, SsiAccount } from "../types/api";

import { apiBase } from "./apiBase";
import { conversationKeyHeader } from "./conversationApi";
import type { FinancialFollowup } from "./financialReportsApi";

type ConversationQueryOptions = { conversationId?: string; clientTurnId?: string };
type QueryStreamOptions = ConversationQueryOptions & {
  onProgress?: (event: QueryProgressEvent) => void;
  signal?: AbortSignal;
  financialFollowup?: FinancialFollowup;
  financialNewQuestion?: true;
  financialDocumentId?: string;
  planFollowup?: PlanFollowup;
  portfolioAccount?: string;
};

function queryHeaders(conversation?: ConversationQueryOptions, accept?: string) {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (accept) headers.Accept = accept;
  if (conversation?.conversationId || conversation?.clientTurnId) Object.assign(headers, conversationKeyHeader());
  return headers;
}

function conversationFields(conversation?: ConversationQueryOptions) {
  return {
    ...(conversation?.conversationId ? { conversation_id: conversation.conversationId } : {}),
    ...(conversation?.clientTurnId ? { client_turn_id: conversation.clientTurnId } : {}),
  };
}

export const queryApi = {
  async portfolioConsent(): Promise<{ allowed: boolean }> {
    const response = await fetch(`${apiBase}/portfolio/chat/consent`, {
      credentials: "include", cache: "no-store",
    });
    if (!response.ok) throw new Error("Chưa kiểm tra được quyền chia sẻ danh mục.");
    return response.json();
  },
  async setPortfolioConsent(accountId: string, allowed: boolean): Promise<{ allowed: boolean }> {
    const response = await fetch(`${apiBase}/portfolio/chat/consent`, {
      method: "PUT", credentials: "include", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-AstroFi-Expected-Account": accountId },
      body: JSON.stringify({ allowed }),
    });
    if (!response.ok) throw new Error("Chưa lưu được lựa chọn. Bạn thử lại nhé.");
    return response.json();
  },
  async portfolioAccounts(signal?: AbortSignal): Promise<{ source: "live" | "saved"; accounts: SsiAccount[] }> {
    const response = await fetch(`${apiBase}/portfolio/chat/accounts`, {
      credentials: "include", cache: "no-store", signal,
    });
    if (!response.ok) throw new Error("Chưa tải được tiểu khoản SSI.");
    return response.json();
  },
  async geminiStatus(): Promise<{ enabled: boolean; model: string; requests_per_minute: number; requests_per_day: number }> {
    const response = await fetch(`${apiBase}/query/gemini/status`);
    if (!response.ok) throw new Error(`Chưa kiểm tra được trạng thái AI (${response.status}).`);
    return (await response.json()) as { enabled: boolean; model: string; requests_per_minute: number; requests_per_day: number };
  },
  async ask(
    question: string,
    selection?: { asOf?: string; snapshotId?: string; newsMode?: "live" | "snapshot" },
    conversation?: ConversationQueryOptions,
  ): Promise<QueryResponse> {
    const response = await fetch(`${apiBase}/query`, {
      method: "POST",
      credentials: "include",
      headers: queryHeaders(conversation),
      body: JSON.stringify({ question, channel: "web", context: { as_of: selection?.asOf }, dataset_snapshot_id: selection?.snapshotId, options: { include_trace: true, top_k: 8, news_mode: selection?.newsMode }, ...conversationFields(conversation) }),
    });
    if (!response.ok) throw new Error(`Query failed with status ${response.status}`);
    return (await response.json()) as QueryResponse;
  },
  async trace(traceId: string): Promise<QueryResponse> {
    const response = await fetch(`${apiBase}/traces/${encodeURIComponent(traceId)}`, {
      credentials: "include",
      headers: conversationKeyHeader(),
    });
    if (!response.ok) throw new Error(`Trace failed with status ${response.status}`);
    return (await response.json()) as QueryResponse;
  },
  async askStream(
    question: string,
    selection: { asOf?: string; snapshotId?: string; newsMode?: "live" | "snapshot" } | undefined,
    options: QueryStreamOptions = {},
  ): Promise<QueryResponse> {
    const response = await fetch(`${apiBase}/query/stream`, {
      method: "POST",
      credentials: "include",
      headers: queryHeaders(options, "text/event-stream"),
      body: JSON.stringify({
        question,
        channel: "web",
        context: { as_of: selection?.asOf, document_id: options.financialDocumentId },
        dataset_snapshot_id: selection?.snapshotId,
        options: {
          include_trace: true,
          top_k: 8,
          news_mode: selection?.newsMode,
          financial_followup: options.financialFollowup,
          financial_new_question: options.financialNewQuestion,
          plan_followup: options.planFollowup,
          portfolio_account: options.portfolioAccount,
        },
        ...conversationFields(options),
      }),
      signal: options.signal,
    });
    if (!response.ok) {
      const body = await response.text().catch(() => "");
      let message = `Query stream failed with status ${response.status}`;
      try {
        const parsed = JSON.parse(body) as { detail?: unknown; message?: unknown };
        const detail = parsed.detail ?? parsed.message;
        if (typeof detail === "string" && detail.trim()) message = detail;
      } catch {
        // Keep the status-only message for non-JSON error responses.
      }
      throw new Error(message);
    }
    if (!response.body) throw new Error("Kết nối xử lý không có dữ liệu phản hồi.");

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let eventName = "message";
    let dataLines: string[] = [];
    let result: QueryResponse | null = null;
    let serverError: string | null = null;

    const dispatch = (block: string) => {
      for (const line of block.split(/\r?\n/)) {
        if (!line || line.startsWith(":")) continue;
        const separator = line.indexOf(":");
        const field = separator < 0 ? line : line.slice(0, separator);
        const value = separator < 0 ? "" : line.slice(separator + 1).replace(/^ /, "");
        if (field === "event") eventName = value || "message";
        else if (field === "data") dataLines.push(value);
      }
      if (dataLines.length) {
        const data = dataLines.join("\n");
        if (eventName === "progress") {
          const progress = JSON.parse(data) as QueryProgressEvent;
          options.onProgress?.(progress);
        } else if (eventName === "result") {
          result = JSON.parse(data) as QueryResponse;
        } else if (eventName === "error") {
          const payload = JSON.parse(data) as { message?: unknown };
          serverError = typeof payload.message === "string" ? payload.message : "Yêu cầu xử lý thất bại.";
        }
      }
      eventName = "message";
      dataLines = [];
    };

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary = /\r?\n\r?\n/.exec(buffer);
        while (boundary && boundary.index !== undefined) {
          dispatch(buffer.slice(0, boundary.index));
          buffer = buffer.slice(boundary.index + boundary[0].length);
          if (serverError) throw new Error(serverError);
          boundary = /\r?\n\r?\n/.exec(buffer);
        }
      }
      buffer += decoder.decode();
      if (buffer.trim()) dispatch(buffer);
      if (serverError) throw new Error(serverError);
      if (!result) throw new Error("Luồng xử lý đã kết thúc mà chưa có kết quả.");
      return result;
    } catch (error) {
      await reader.cancel().catch(() => undefined);
      if (options.signal?.aborted) throw error;
      if (error instanceof SyntaxError) throw new Error("Không đọc được dữ liệu từ luồng xử lý.");
      throw error;
    } finally {
      reader.releaseLock();
    }
  },
  async newsLibrary(limit = 50, search = "", ticker = "", includeTickers = false): Promise<NewsLibraryResponse> {
    const params = new URLSearchParams({ limit: String(limit) });
    const normalizedSearch = search.trim();
    if (normalizedSearch) params.set("search", normalizedSearch);
    if (ticker) params.set("ticker", ticker);
    if (includeTickers) params.set("include_tickers", "true");
    const response = await fetch(`${apiBase}/query/news/library?${params.toString()}`);
    if (!response.ok) throw new Error(`News library failed with status ${response.status}`);
    return (await response.json()) as NewsLibraryResponse;
  },
};
