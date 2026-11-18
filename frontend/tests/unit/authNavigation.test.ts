import { describe, expect, it } from "vitest";

import { loginPath, safeAuthNext } from "../../src/features/auth/authNavigation";

describe("account return navigation", () => {
  it.each(["/portfolio", "/connections", "/chat", "/news?symbol=FPT", "/asset/FPT?range=3m"])("retains an allowed destination: %s", (destination) => {
    expect(safeAuthNext(destination)).toBe(destination);
    expect(new URLSearchParams(loginPath(destination).split("?")[1]).get("next")).toBe(destination);
  });
  it.each([null, "https://outside.test/", "//outside.test/", "/\\outside.test", "/login", "/reset-password#token=private", "/chat#token=private", "javascript:alert(1)", "/not-a-page"])("rejects an unsafe or token-bearing return path: %s", (destination) => {
    expect(safeAuthNext(destination)).toBe("/chat");
  });
});
