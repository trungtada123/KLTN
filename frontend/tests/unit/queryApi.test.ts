import { afterEach, describe, expect, it, vi } from "vitest";

import { apiBase } from "../../src/api/apiBase";
import { queryApi } from "../../src/api/queryApi";

afterEach(() => vi.unstubAllGlobals());

describe("workspace smoke", () => {
  it("sends an owned plan option by prior conversation turn and index only", async () => {
    const capability = "owned_plan_capability_for_testing_01234567890";
    vi.stubGlobal("localStorage", { getItem: () => capability });
    const response = { trace_id: "trace-plan", status: "partial", answer: "Cần làm rõ", claims: [], warnings: [], dataset_snapshot_id: "" };
    const fetchMock = vi.fn().mockResolvedValue(new Response(`event: result\ndata: ${JSON.stringify(response)}\n\n`));
    vi.stubGlobal("fetch", fetchMock);

    await queryApi.askStream("Báo cáo riêng", undefined, {
      conversationId: "conversation-a", clientTurnId: "new-turn",
      planFollowup: { turn_id: "prior-conversation-turn", option_index: 1 },
    });

    const request = JSON.parse(fetchMock.mock.calls[0]?.[1]?.body as string);
    expect(request).toMatchObject({ conversation_id: "conversation-a", client_turn_id: "new-turn" });
    expect(request.options.plan_followup).toEqual({ turn_id: "prior-conversation-turn", option_index: 1 });
    expect(request.options).not.toHaveProperty("financial_followup");
    expect(request.options.plan_followup).not.toHaveProperty("value");
    expect(fetchMock.mock.calls[0]?.[1]?.headers["X-Conversation-Key"]).toBe(capability);
  });

  it("opens traces with the current conversation capability and preserves owner scope", async () => {
    const capability = "owned_trace_capability_for_testing_0123456789";
    vi.stubGlobal("localStorage", { getItem: () => capability });
    const fetchMock = vi.fn().mockResolvedValue(Response.json({
      trace_id: "trace/a", owner_scoped: true, status: "success", answer: "Private result",
      claims: [], warnings: [], dataset_snapshot_id: "snapshot-a",
    }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(queryApi.trace("trace/a")).resolves.toMatchObject({ owner_scoped: true });
    expect(fetchMock).toHaveBeenCalledWith(`${apiBase}/traces/trace%2Fa`, {
      credentials: "include",
      headers: { "X-Conversation-Key": capability },
    });
  });

  it("keeps the API contract versioned", () => {
    expect(apiBase).toContain("/api/v1");
  });

  it("loads the durable news-library metadata without requesting article text", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      total_articles: 1,
      total_versions: 2,
      items: [{ id: "doc-1", title: "Market update", source: "Example News", url: "https://example.org/story", version_count: 2, tickers: ["FPT"] }],
      storage: "database",
      content_policy: "excerpts_and_links",
    }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await queryApi.newsLibrary(50);

    expect(fetchMock).toHaveBeenCalledWith(`${apiBase}/query/news/library?limit=50`);
    expect(result.total_articles).toBe(1);
    expect(result.items[0]?.title).toBe("Market update");
    expect(result).not.toHaveProperty("full_text");
  });

  it("sends a trimmed search term to the backend-wide news-library search", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      total_articles: 250,
      total_versions: 320,
      filtered_articles: 7,
      items: [],
      storage: "database",
      content_policy: "excerpts_and_links",
    }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await queryApi.newsLibrary(50, "  FPT  ");

    expect(fetchMock).toHaveBeenCalledWith(`${apiBase}/query/news/library?limit=50&search=FPT`);
    expect(result.filtered_articles).toBe(7);
    expect(result.total_articles).toBe(250);
  });

  it("parses split UTF-8 progress and result SSE frames while preserving query options", async () => {
    const values = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => values.set(key, value),
      removeItem: (key: string) => values.delete(key),
    });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValueOnce("11111111-1111-4111-8111-111111111111").mockReturnValueOnce("22222222-2222-4222-8222-222222222222") });
    const payload = [
      ": keep-alive",
      "",
      "event: progress",
      'data: {"sequence":1,"stage":"news_verification","state":"running","label":"Đang xác minh bài báo","detail":"Đối chiếu nội dung và thời điểm","agents":["news"],"counts":{"articles":3},"elapsed_ms":840}',
      "",
      "event: result",
      'data: {"trace_id":"tr_123","status":"success","answer":"Đã xong ✓","claims":[],"warnings":[],"dataset_snapshot_id":"news-456","conversation_id":"conversation-1","turn_id":"turn-1"}',
      "",
    ].join("\r\n") + "\r\n";
    const bytes = new TextEncoder().encode(payload);
    const responseStream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (let index = 0; index < bytes.length; index += 1) {
          controller.enqueue(bytes.slice(index, index + 1));
        }
        controller.close();
      },
    });
    const fetchMock = vi.fn().mockResolvedValue(new Response(responseStream, {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    const onProgress = vi.fn();

    const result = await queryApi.askStream("Tin FPT", {
      asOf: "2026-10-03T10:00:00.000Z",
      snapshotId: "news-previous",
      newsMode: "snapshot",
    }, { signal: controller.signal, onProgress, conversationId: "conversation-1", clientTurnId: "turn-1" });

    expect(fetchMock).toHaveBeenCalledWith(`${apiBase}/query/stream`, expect.objectContaining({
      method: "POST",
      signal: controller.signal,
      headers: expect.objectContaining({ Accept: "text/event-stream", "X-Conversation-Key": expect.any(String) }),
    }));
    expect(JSON.parse(fetchMock.mock.calls[0]?.[1]?.body as string)).toMatchObject({
      question: "Tin FPT",
      context: { as_of: "2026-10-03T10:00:00.000Z" },
      dataset_snapshot_id: "news-previous",
      options: { news_mode: "snapshot" },
      conversation_id: "conversation-1",
      client_turn_id: "turn-1",
    });
    expect(onProgress).toHaveBeenCalledWith(expect.objectContaining({
      sequence: 1,
      label: "Đang xác minh bài báo",
      detail: "Đối chiếu nội dung và thời điểm",
    }));
    expect(result.answer).toBe("Đã xong ✓");
    expect(result.conversation_id).toBe("conversation-1");
    expect(result.turn_id).toBe("turn-1");
  });

  it("surfaces server-sent error events instead of treating them as completed answers", async () => {
    const body = 'event: error\ndata: {"message":"News storage is unavailable"}\n\n';
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(body, {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    })));

    await expect(queryApi.askStream("Tin FPT", undefined)).rejects.toThrow("News storage is unavailable");
  });
});
