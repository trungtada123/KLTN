import { describe, expect, it } from "vitest";

describe("workspace smoke", () => {
  it("keeps the API contract versioned", () => {
    expect(import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1").toContain("/api/v1");
  });
});
