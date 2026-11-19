import { describe, expect, it } from "vitest";

import { deriveAgentStatuses } from "../../src/features/chat/ChatConversationPage";
import { queryProgressLabel } from "../../src/features/chat/queryProgress";
import type { QueryProgressEvent } from "../../src/types/api";

function event(
  sequence: number,
  stage: QueryProgressEvent["stage"],
  state: QueryProgressEvent["state"],
  agents?: string[],
): QueryProgressEvent {
  return { sequence, stage, state, label: `Mốc ${sequence}`, elapsed_ms: sequence * 100, agents };
}

describe("chat agent statuses", () => {
  it("does not expose the provider in historical progress labels", () => {
    expect(queryProgressLabel("Gemini đang diễn đạt từ ô nguồn đã kiểm"))
      .toBe("AI đang diễn đạt từ ô nguồn đã kiểm");
  });

  it("keeps server-selected agents independent as their actual stages progress", () => {
    const statuses = deriveAgentStatuses([
      event(1, "routing", "running"),
      event(2, "routing", "completed", ["news", "market", "synthesis"]),
      event(3, "news_storage", "running"),
      event(4, "market", "completed"),
    ], "processing", true);

    expect(statuses).toEqual([
      { agent: "news", state: "running" },
      { agent: "market", state: "completed" },
      { agent: "synthesis", state: "selected" },
    ]);
  });

  it("shows concurrent server-reported operations and preserves warning states", () => {
    const statuses = deriveAgentStatuses([
      event(1, "routing", "completed", ["news", "market", "synthesis"]),
      event(2, "news_storage", "completed"),
      event(3, "news_verification", "warning"),
      event(4, "market", "running"),
      event(5, "synthesis", "running"),
    ], "processing", true);

    expect(statuses.map(({ agent, state }) => [agent, state])).toEqual([
      ["news", "warning"],
      ["market", "running"],
      ["synthesis", "running"],
    ]);
  });

  it("does not leave a cancelled or interrupted operation looking active", () => {
    const progress = [
      event(1, "routing", "completed", ["market"]),
      event(2, "market", "running"),
    ];

    expect(deriveAgentStatuses(progress, "cancelled", false)).toEqual([
      { agent: "market", state: "stopped" },
    ]);
    expect(deriveAgentStatuses(progress, "error", false)).toEqual([
      { agent: "market", state: "interrupted" },
    ]);
  });
  it("does not report general work completed when only routing has finished", () => {
    const selected = event(1, "routing", "completed", ["general"]);
    expect(deriveAgentStatuses([selected], "processing", true)).toEqual([
      { agent: "general", state: "selected" },
    ]);
    expect(deriveAgentStatuses([
      selected, event(2, "general", "running", ["general"]),
    ], "processing", true)).toEqual([{ agent: "general", state: "running" }]);
  });

  it("shows final synthesis when the server actually starts it after branch execution", () => {
    expect(deriveAgentStatuses([
      event(1, "routing", "completed", ["market"]),
      event(2, "market", "completed"),
      event(3, "synthesis", "running", ["synthesis"]),
    ], "processing", true)).toEqual([
      { agent: "market", state: "completed" },
      { agent: "synthesis", state: "running" },
    ]);
  });

});
