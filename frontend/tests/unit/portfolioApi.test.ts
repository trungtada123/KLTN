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
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ actor_id: "actor-1", expires_at: "2099-01-01T00:00:00Z", kind: "browser_session" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    await marketApi.ssiOverview("session-1", "001", controller.signal);

    expect(fetchMock).toHaveBeenCalledWith(`${apiBase}/portfolio/ssi/overview`, expect.objectContaining({
      method: "POST",
      signal: controller.signal,
      credentials: "include",
    }));
    const liveRequest = fetchMock.mock.calls.find(([url]) => url === `${apiBase}/portfolio/ssi/overview`);
    expect(JSON.parse(liveRequest?.[1]?.body as string)).toEqual({
      session_id: "session-1",
      account_no: "001",
    });
  });
});
