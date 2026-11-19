import { afterEach, expect, it, vi } from "vitest";
import { marketApi } from "../../src/api/marketApi";

afterEach(() => vi.unstubAllGlobals());

it("uses an encoded snapshot/ticker history path", async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);

  await marketApi.snapshotHistory("snapshot/a", "HPG");

  expect(fetchMock.mock.calls[0]?.[0]).toContain("/market/snapshots/snapshot%2Fa/history/HPG");
});
