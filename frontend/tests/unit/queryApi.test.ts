import { describe, expect, it } from "vitest";

import { apiBase } from "../../src/api/apiBase";

describe("workspace smoke", () => {
  it("keeps the API contract versioned", () => {
    expect(apiBase).toContain("/api/v1");
  });
});
