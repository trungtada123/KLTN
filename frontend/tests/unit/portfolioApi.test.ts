import { afterEach, describe, expect, it, vi } from "vitest";

import { apiBase } from "../../src/api/apiBase";
import { marketApi } from "../../src/api/marketApi";

afterEach(() => vi.unstubAllGlobals());

describe("SSI live portfolio API", () => {
  it("forwards cancellation and the selected account to the live request", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}", {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    await marketApi.ssiOverview("session-1", "001", controller.signal);

    expect(fetchMock).toHaveBeenCalledWith(`${apiBase}/portfolio/ssi/overview`, expect.objectContaining({
      method: "POST",
      signal: controller.signal,
    }));
    expect(JSON.parse(fetchMock.mock.calls[0]?.[1]?.body as string)).toEqual({
      session_id: "session-1",
      account_no: "001",
    });
  });
});
