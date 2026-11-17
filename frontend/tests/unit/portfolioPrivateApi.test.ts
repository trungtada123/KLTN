import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

beforeEach(() => vi.resetModules());
afterEach(() => vi.unstubAllGlobals());

const identity = { actor_id: "browser-a", expires_at: "2099-01-01T00:00:00Z", kind: "browser_session" };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

describe("private portfolio requests", () => {
  it("uses the browser cookie and carries the selected sample case without claiming a user header", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json(identity)).mockResolvedValueOnce(json({ provider: "sample" }));
    vi.stubGlobal("fetch", fetchMock);
    const { portfolioAnalysisApi } = await import("../../src/api/portfolioAnalysisApi");

    await portfolioAnalysisApi.sample("missing_cost");

    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({ method: "POST", credentials: "include" });
    const [url, request] = fetchMock.mock.calls[1]!;
    expect(url).toContain("/portfolio/sample?case=missing_cost");
    expect(request.credentials).toBe("include");
    expect(request.headers).not.toHaveProperty("X-User-ID");
  });

  it("keeps a live failure as a failure and never fetches sample data", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json(identity)).mockResolvedValueOnce(json({ detail: "SSI chưa trả nguồn" }, 503));
    vi.stubGlobal("fetch", fetchMock);
    const { portfolioAnalysisApi } = await import("../../src/api/portfolioAnalysisApi");

    await expect(portfolioAnalysisApi.analyze({ source: "live", session_id: "ssi-a", account_no: "cash-a" })).rejects.toThrow("SSI chưa trả nguồn");

    expect(JSON.parse(fetchMock.mock.calls[1]?.[1]?.body as string)).toEqual({ source: "live", session_id: "ssi-a", account_no: "cash-a" });
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/sample"))).toBe(false);
  });

  it("does not send an analysis request after the selected account's request is canceled", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json(identity));
    vi.stubGlobal("fetch", fetchMock);
    const { portfolioAnalysisApi } = await import("../../src/api/portfolioAnalysisApi");
    const controller = new AbortController();
    controller.abort();

    await expect(portfolioAnalysisApi.analyze({ source: "sample", sample_case: "complete" }, {}, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("opens a fresh identity after ending the private browser session", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json(identity)).mockResolvedValueOnce(new Response(null, { status: 204 })).mockResolvedValueOnce(json({ ...identity, actor_id: "browser-b" }));
    vi.stubGlobal("fetch", fetchMock);
    const { ensurePrivateSession, endPrivateSession } = await import("../../src/api/privateSession");

    expect((await ensurePrivateSession()).actor_id).toBe("browser-a");
    await endPrivateSession();
    expect((await ensurePrivateSession()).actor_id).toBe("browser-b");
    expect(fetchMock.mock.calls[1]?.[1]).toMatchObject({ method: "DELETE", credentials: "include" });
  });

  it("rejects an analysis response that arrives after the private session has ended", async () => {
    let completeAnalysis: ((response: Response) => void) | undefined;
    const fetchMock = vi.fn().mockImplementation((url: string, request: RequestInit) => {
      if (request.method === "DELETE") return Promise.resolve(new Response(null, { status: 204 }));
      if (url.endsWith("/identity/session")) return Promise.resolve(json(identity));
      return new Promise<Response>((resolve) => { completeAnalysis = resolve; });
    });
    vi.stubGlobal("fetch", fetchMock);
    const { portfolioAnalysisApi } = await import("../../src/api/portfolioAnalysisApi");
    const { endPrivateSession } = await import("../../src/api/privateSession");
    const analysis = portfolioAnalysisApi.analyze({ source: "sample", sample_case: "complete" });
    await vi.waitFor(() => expect(completeAnalysis).toBeDefined());

    await endPrivateSession();
    completeAnalysis!(json({ overview: { account: "old-private-account" } }));

    await expect(analysis).rejects.toThrow("Phiên riêng đã thay đổi");
  });

  it("preserves account selection on the same actor refresh and clears it for another tab's session change", async () => {
    const target = new EventTarget();
    const sessionValues = new Map<string, string>();
    const localValues = new Map<string, string>();
    const storage = (values: Map<string, string>) => ({
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => { values.set(key, value); },
      removeItem: (key: string) => { values.delete(key); },
    });
    vi.stubGlobal("window", target);
    vi.stubGlobal("sessionStorage", storage(sessionValues));
    vi.stubGlobal("localStorage", storage(localValues));
    const fetchMock = vi.fn().mockResolvedValueOnce(json(identity)).mockResolvedValueOnce(json(identity));
    vi.stubGlobal("fetch", fetchMock);
    const { ensurePrivateSession, assertPrivateSessionCurrent } = await import("../../src/api/privateSession");
    const original = await ensurePrivateSession();
    sessionValues.set("ssiTradingSessionId", "selected-ssi-session");

    await ensurePrivateSession(true);
    expect(sessionValues.get("ssiTradingSessionId")).toBe("selected-ssi-session");
    assertPrivateSessionCurrent(original);

    localValues.set("astroFiPrivateBrowserActor", "browser-b");
    const event = Object.assign(new Event("storage"), { key: "astroFiPrivateBrowserActor", newValue: "browser-b" });
    target.dispatchEvent(event);
    expect(sessionValues.has("ssiTradingSessionId")).toBe(false);
    expect(() => assertPrivateSessionCurrent(original)).toThrow("Phiên riêng đã thay đổi");
  });
});
