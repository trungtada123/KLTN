import type { ConversationDetail, ConversationListResponse, ConversationSummary } from "../types/api";

import { apiBase } from "./apiBase";

const CONVERSATION_KEY_STORAGE = "astrofi_conversation_key_v1";
const SELECTED_CONVERSATION_STORAGE = "astrofi_selected_conversation_v1";
const CONVERSATION_DRAFT_STORAGE = "astrofi_chat_draft_v1";
let browserOwner: string | null = null;
let browserOwnerVersion = 0;
let accountSelection: string | null = null;
let accountDraft = "";

export function setConversationBrowserOwner(owner: string | null) {
  if (browserOwner === owner) return;
  browserOwner = owner;
  browserOwnerVersion += 1;
  accountSelection = null;
  accountDraft = "";
}

export function conversationBrowserOwnerVersion() {
  return browserOwnerVersion;
}

function storageValue(key: string) {
  try {
    return globalThis.localStorage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

export function selectedConversationId() {
  return browserOwner ? accountSelection : storageValue(SELECTED_CONVERSATION_STORAGE);
}

export function saveSelectedConversationId(id: string | null) {
  if (browserOwner) {
    accountSelection = id;
    return;
  }
  try {
    if (id) globalThis.localStorage?.setItem(SELECTED_CONVERSATION_STORAGE, id);
    else globalThis.localStorage?.removeItem(SELECTED_CONVERSATION_STORAGE);
  } catch {
    // Conversation selection is also held in page state for this visit.
  }
}

export function readChatDraft() {
  return browserOwner ? accountDraft : storageValue(CONVERSATION_DRAFT_STORAGE) ?? "";
}

export function saveChatDraft(question: string) {
  if (browserOwner) {
    accountDraft = question;
    return;
  }
  try {
    if (question) globalThis.localStorage?.setItem(CONVERSATION_DRAFT_STORAGE, question);
    else globalThis.localStorage?.removeItem(CONVERSATION_DRAFT_STORAGE);
  } catch {
    // The composer remains usable when browser storage is disabled.
  }
}

function conversationKey() {
  const existing = storageValue(CONVERSATION_KEY_STORAGE);
  if (existing && /^[A-Za-z0-9_-]{32,128}$/.test(existing)) return existing;

  const cryptoApi = globalThis.crypto;
  if (!cryptoApi?.randomUUID) throw new Error("Trình duyệt chưa hỗ trợ tạo khóa riêng cho lịch sử trò chuyện.");
  const key = `${cryptoApi.randomUUID().replaceAll("-", "")}${cryptoApi.randomUUID().replaceAll("-", "")}`;
  try {
    if (!globalThis.localStorage) throw new Error("Browser storage is unavailable");
    globalThis.localStorage.setItem(CONVERSATION_KEY_STORAGE, key);
  } catch {
    throw new Error("Không thể lưu khóa lịch sử trò chuyện trong trình duyệt.");
  }
  return key;
}

export function conversationKeyHeader(): Record<string, string> {
  return browserOwner ? {} : { "X-Conversation-Key": conversationKey() };
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const ownerVersion = browserOwnerVersion;
  const headers = new Headers(init.headers);
  if (!browserOwner) headers.set("X-Conversation-Key", conversationKey());
  const timeout = AbortSignal.timeout(15000);
  const signal = init.signal ? AbortSignal.any([init.signal, timeout]) : timeout;
  const response = await fetch(`${apiBase}/conversations${path}`, { ...init, headers, signal, credentials: "include" }).catch((error: unknown) => {
    if (timeout.aborted && signal.reason === timeout.reason) {
      throw new Error("Máy chủ phản hồi quá chậm. Hãy kiểm tra kết nối rồi thử lại.");
    }
    throw error;
  });
  if (ownerVersion !== browserOwnerVersion) throw new DOMException("Phiên đăng nhập đã thay đổi.", "AbortError");
  if (!response.ok) {
    const body = await response.text().catch(() => "");
    let message = `Không thể tải lịch sử trò chuyện (mã ${response.status}).`;
    try {
      const payload = JSON.parse(body) as { detail?: unknown; message?: unknown };
      const detail = payload.detail ?? payload.message;
      if (typeof detail === "string" && detail.trim()) message = detail;
    } catch {
      // Keep a short status-based error for non-JSON responses.
    }
    const error = new Error(message);
    Object.assign(error, { status: response.status });
    throw error;
  }
  if (response.status === 204) return undefined as T;
  const payload = await response.json() as T;
  if (ownerVersion !== browserOwnerVersion) throw new DOMException("Phiên đăng nhập đã thay đổi.", "AbortError");
  return payload;
}

export const conversationApi = {
  list(offset = 0, limit = 50): Promise<ConversationListResponse> {
    const params = new URLSearchParams();
    if (offset > 0) params.set("offset", String(offset));
    if (limit !== 50) params.set("limit", String(limit));
    const query = params.size ? `?${params.toString()}` : "";
    return request<ConversationListResponse>(query);
  },
  create(title?: string): Promise<ConversationSummary> {
    const boundedTitle = Array.from(title?.trim() ?? "").slice(0, 160).join("");
    return request<ConversationSummary>("", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(boundedTitle ? { title: boundedTitle } : {}),
    });
  },
  detail(id: string, signal?: AbortSignal): Promise<ConversationDetail> {
    return request<ConversationDetail>(`/${encodeURIComponent(id)}`, { signal });
  },
  delete(id: string): Promise<void> {
    return request<void>(`/${encodeURIComponent(id)}`, { method: "DELETE" });
  },
};

export function isConversationNotFound(error: unknown) {
  return error instanceof Error && "status" in error && error.status === 404;
}
