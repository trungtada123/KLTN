import { describe, expect, it } from "vitest";

import { readChatNavigationIntent, restoreConversationQuerySettings } from "../../src/features/chat/conversationSettings";
import type { ConversationTurn } from "../../src/types/api";

const completedTurn: ConversationTurn = {
  id: "turn-1",
  question: "Tin FPT tuần này?",
  status: "success",
  response: {
    trace_id: "trace-1",
    status: "success",
    answer: "Kết quả đã lưu",
    claims: [],
    warnings: [],
    dataset_snapshot_id: "result-snapshot-1",
  },
};

describe("conversation query settings", () => {
  it("accepts a library snapshot intent and preserves existing question-only links", () => {
    expect(readChatNavigationIntent({ newsMode: "snapshot", newConversation: true })).toEqual({
      question: undefined, newsMode: "snapshot", newConversation: true,
    });
    expect(readChatNavigationIntent({ question: "Tin FPT?" })).toEqual({
      question: "Tin FPT?", newsMode: undefined, newConversation: false,
    });
    expect(readChatNavigationIntent({ newsMode: "untrusted", newConversation: true })).toBeNull();
    expect(readChatNavigationIntent(null)).toBeNull();
  });
  it("restores the resolved date while keeping a live result unpinned", () => {
    const settings = restoreConversationQuerySettings({
      ...completedTurn,
      request_context: {
        context: { as_of: "2026-10-03T10:00:00Z" },
        resolved_context: { as_of: "2026-10-07T10:00:00Z" },
        effective_dataset_snapshot_id: null,
      },
      request_options: { news_mode: "live" },
    });

    expect(new Date(settings.asOf).getTime()).toBe(new Date("2026-10-07T10:00:00Z").getTime());
    expect(settings.newsMode).toBe("live");
    expect(settings.snapshotId).toBe("");
    expect(settings.snapshotId).not.toBe(completedTurn.response?.dataset_snapshot_id);
  });

  it("restores the effective historical snapshot pin", () => {
    const settings = restoreConversationQuerySettings({
      ...completedTurn,
      request_context: {
        context: { as_of: "2026-09-30T00:00:00Z" },
        requested_dataset_snapshot_id: "news-requested-1",
        effective_dataset_snapshot_id: "news-effective-1",
      },
      request_options: { news_mode: "snapshot" },
    });

    expect(settings.newsMode).toBe("snapshot");
    expect(settings.snapshotId).toBe("news-effective-1");
  });

  it("uses the effective request pin when no explicit request ID is present", () => {
    const settings = restoreConversationQuerySettings({
      ...completedTurn,
      request_context: { effective_dataset_snapshot_id: "news-effective-1" },
      request_options: { news_mode: "auto" },
    });

    expect(settings.newsMode).toBe("auto");
    expect(settings.snapshotId).toBe("news-effective-1");
  });

  it("uses the requested pin only for legacy turns without an effective pin field", () => {
    const settings = restoreConversationQuerySettings({
      ...completedTurn,
      request_context: {
        requested_dataset_snapshot_id: "legacy-requested-1",
      },
    });

    expect(settings.snapshotId).toBe("legacy-requested-1");
  });

  it("keeps restored inherited mode when raw options contain null", () => {
    const settings = restoreConversationQuerySettings({
      ...completedTurn,
      request_context: {
        resolved_options: { news_mode: "snapshot" },
      },
      request_options: { news_mode: null },
    });

    expect(settings.newsMode).toBe("snapshot");
  });

  it("treats explicit resolved nulls as clearing stale raw date and snapshot settings", () => {
    const settings = restoreConversationQuerySettings({
      ...completedTurn,
      request_context: {
        context: {
          as_of: "2026-10-01T10:00:00Z",
          dataset_snapshot_id: "old-context-pin",
        },
        resolved_context: { as_of: null },
        requested_dataset_snapshot_id: "old-requested-pin",
        effective_dataset_snapshot_id: null,
      },
      request_options: { news_mode: "live" },
    });

    expect(settings.asOf).toBe("");
    expect(settings.snapshotId).toBe("");
    expect(settings.newsMode).toBe("live");
  });
});
