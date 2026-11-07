import { afterEach, describe, expect, it, vi } from "vitest";

import { apiBase } from "../../src/api/apiBase";
import { conversationApi } from "../../src/api/conversationApi";

function memoryStorage() {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("conversation API", () => {
  it("uses one stable browser capability to list and restore saved turns", async () => {
    vi.stubGlobal("localStorage", memoryStorage());
    const randomUUID = vi.fn().mockReturnValueOnce("11111111-1111-4111-8111-111111111111").mockReturnValueOnce("22222222-2222-4222-8222-222222222222");
    vi.stubGlobal("crypto", { randomUUID });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ conversations: [{ id: "conversation-1", title: "Tin FPT", created_at: "2026-10-08T01:00:00Z", updated_at: "2026-10-08T01:02:00Z" }], offset: 0, limit: 50, total: 1, has_more: false }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: "conversation-1", title: "Tin FPT", created_at: "2026-10-08T01:00:00Z", updated_at: "2026-10-08T01:02:00Z", turns: [{ id: "turn-1", question: "Tin FPT?", status: "success", response: { trace_id: "trace-1", status: "success", answer: "Kết quả", claims: [], warnings: [], dataset_snapshot_id: "news-1" } }] }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const list = await conversationApi.list();
    const detail = await conversationApi.detail("conversation-1");

    expect(list.conversations[0]?.title).toBe("Tin FPT");
    expect(detail.turns[0]?.response?.answer).toBe("Kết quả");
    expect(randomUUID).toHaveBeenCalledTimes(2);
    const firstHeaders = fetchMock.mock.calls[0]?.[1]?.headers as Headers;
    const secondHeaders = fetchMock.mock.calls[1]?.[1]?.headers as Headers;
    const capability = firstHeaders.get("X-Conversation-Key");
    expect(capability).toMatch(/^[0-9a-f]{64}$/);
    expect(secondHeaders.get("X-Conversation-Key")).toBe(capability);
    expect(fetchMock).toHaveBeenNthCalledWith(1, `${apiBase}/conversations`, expect.any(Object));
    expect(fetchMock).toHaveBeenNthCalledWith(2, `${apiBase}/conversations/conversation-1`, expect.any(Object));
  });

  it("sends a title when creating a new conversation", async () => {
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("33333333-3333-4333-8333-333333333333") });
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ id: "conversation-2", title: "Giá FPT", created_at: "2026-10-08T01:00:00Z", updated_at: "2026-10-08T01:00:00Z" }), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);

    await conversationApi.create("Giá FPT");

    expect(JSON.parse(fetchMock.mock.calls[0]?.[1]?.body as string)).toEqual({ title: "Giá FPT" });
  });

  it("bounds the conversation title when the first question is longer than the title limit", async () => {
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("33333333-3333-4333-8333-333333333333") });
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}", { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);

    const prefix = "á".repeat(159) + "📊";
    await conversationApi.create(prefix + " dẫn cả hai nguồn");

    expect(JSON.parse(fetchMock.mock.calls[0]?.[1]?.body as string)).toEqual({ title: prefix });
  });

  it("requests older conversation pages by offset", async () => {
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("44444444-4444-4444-8444-444444444444") });
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ conversations: [], offset: 50, limit: 50, total: 64, has_more: false }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const page = await conversationApi.list(50);

    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${apiBase}/conversations?offset=50`);
    expect(page.has_more).toBe(false);
    expect(page.total).toBe(64);
  });
});
