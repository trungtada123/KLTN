import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  conversationApi, conversationKeyHeader, readChatDraft, saveChatDraft,
  saveSelectedConversationId, selectedConversationId, setConversationBrowserOwner,
} from "../../src/api/conversationApi";

function storage() {
  const values = new Map<string, string>();
  return { values, getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) };
}
beforeEach(() => setConversationBrowserOwner(null));
afterEach(() => { setConversationBrowserOwner(null); vi.unstubAllGlobals(); });

describe("account chat privacy in the browser", () => {
  it("keeps guest drafts available and never saves account drafts or selected IDs into browser storage", () => {
    const browserStorage = storage();
    vi.stubGlobal("localStorage", browserStorage);
    saveChatDraft("Câu hỏi khách");
    saveSelectedConversationId("guest-chat");
    setConversationBrowserOwner("account-a");
    expect(readChatDraft()).toBe("");
    expect(selectedConversationId()).toBeNull();
    saveChatDraft("Câu hỏi riêng A");
    saveSelectedConversationId("private-chat-a");
    expect(readChatDraft()).toBe("Câu hỏi riêng A");
    expect([...browserStorage.values.values()]).toEqual(["Câu hỏi khách", "guest-chat"]);
    setConversationBrowserOwner("account-b");
    expect(readChatDraft()).toBe("");
    expect(selectedConversationId()).toBeNull();
    setConversationBrowserOwner(null);
    expect(readChatDraft()).toBe("Câu hỏi khách");
    expect(selectedConversationId()).toBe("guest-chat");
  });

  it("uses cookies for account chat and does not create or forward a guest history capability", async () => {
    const browserStorage = storage();
    vi.stubGlobal("localStorage", browserStorage);
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ conversations: [] })));
    vi.stubGlobal("fetch", fetchMock);
    setConversationBrowserOwner("account-a");
    expect(conversationKeyHeader()).toEqual({});
    await conversationApi.list();
    expect(fetchMock.mock.calls[0]?.[1]?.credentials).toBe("include");
    expect(new Headers(fetchMock.mock.calls[0]?.[1]?.headers).has("X-Conversation-Key")).toBe(false);
    expect(browserStorage.values.size).toBe(0);
  });

  it.each(["account-b", null])("rejects an old in-flight reply when the owner changes to %s", async (nextOwner) => {
    let complete!: (value: Response) => void;
    vi.stubGlobal("fetch", vi.fn().mockImplementation(() => new Promise<Response>(resolve => { complete = resolve; })));
    setConversationBrowserOwner("account-a");
    const request = conversationApi.create("Câu riêng A");
    setConversationBrowserOwner(nextOwner);
    complete(new Response(JSON.stringify({ id: "private-chat-a" })));
    await expect(request).rejects.toMatchObject({ name: "AbortError" });
    expect(selectedConversationId()).toBeNull();
  });

  it("also rejects a response whose body completes after an account transition", async () => {
    let complete!: (value: unknown) => void;
    const delayedBody = new Promise(resolve => { complete = resolve; });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, status: 200, json: () => delayedBody }));
    setConversationBrowserOwner("account-a");
    const request = conversationApi.detail("private-chat-a");
    await Promise.resolve();
    setConversationBrowserOwner("account-b");
    complete({ id: "private-chat-a", turns: [] });
    await expect(request).rejects.toMatchObject({ name: "AbortError" });
  });
});
