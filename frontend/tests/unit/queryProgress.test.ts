import { describe, expect, it } from "vitest";
import type { QueryProgressEvent } from "../../src/types/api";
import { currentOperation } from "../../src/features/chat/queryProgress";

const progress = (sequence: number, stage: QueryProgressEvent["stage"], state: QueryProgressEvent["state"]): QueryProgressEvent => ({
  sequence, stage, state, label: stage, elapsed_ms: sequence * 10,
});

describe("current server operation", () => {
  it("does not animate completed routing while the news agent is active", () => {
    expect(currentOperation([
      progress(1, "routing", "running"),
      progress(2, "routing", "completed"),
      progress(3, "news_storage", "running"),
    ])?.stage).toBe("news_storage");
  });

  it("closes running operations on a warning as well as completion", () => {
    expect(currentOperation([
      progress(1, "news_storage", "running"),
      progress(2, "news_storage", "warning"),
      progress(3, "synthesis", "running"),
      progress(4, "synthesis", "completed"),
    ])).toBeUndefined();
  });
});
