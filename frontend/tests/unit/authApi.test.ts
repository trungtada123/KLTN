import { afterEach, describe, expect, it, vi } from "vitest";

import { apiBase } from "../../src/api/apiBase";
import { authApi } from "../../src/api/authApi";

const account = { id: "account-a", username: "sample_lan", display_name: "sample_lan" };
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
afterEach(() => vi.unstubAllGlobals());

describe("account authentication API", () => {
  it("resolves guest or legacy sessions with cookies and without a claimed user header", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json({ enabled: true, user: null }))
      .mockResolvedValueOnce(json({ enabled: false, user: null }));
    vi.stubGlobal("fetch", fetchMock);
    expect(await authApi.session()).toEqual({ enabled: true, user: null });
    expect(await authApi.session()).toEqual({ enabled: false, user: null });
    expect(fetchMock.mock.calls[0]).toEqual([`${apiBase}/auth/session`, expect.objectContaining({
      method: "GET", credentials: "include", cache: "no-store",
    })]);
    expect(new Headers(fetchMock.mock.calls[0]?.[1]?.headers).has("X-User-ID")).toBe(false);
  });

  it("logs in using a POST body, with no password in the URL", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json({ enabled: true, user: account }));
    vi.stubGlobal("fetch", fetchMock);
    expect((await authApi.login("sample_lan", "sample-password-only")).user).toEqual(account);
    const [url, options] = fetchMock.mock.calls[0]!;
    expect(url).toBe(`${apiBase}/auth/login`);
    expect(options).toMatchObject({ method: "POST", credentials: "include", cache: "no-store" });
    expect(JSON.parse(options.body)).toEqual({ username: "sample_lan", password: "sample-password-only" });
  });

  it.each([
    ["register", () => authApi.register("Sample_Lan", "sample-password-only", "sample-password-only"), { username: "Sample_Lan", password: "sample-password-only", password_confirmation: "sample-password-only" }],
    ["change-password", () => authApi.changePassword("old-test-password", " new-password-with-spaces ", " new-password-with-spaces "), { current_password: "old-test-password", password: " new-password-with-spaces ", password_confirmation: " new-password-with-spaces " }],
  ] as const)("submits %s through the authenticated same-origin contract", async (path, send, expected) => {
    const fetchMock = vi.fn().mockResolvedValue(json({ message: "Yêu cầu đã được tiếp nhận.", username: "sample_lan" }, 201));
    vi.stubGlobal("fetch", fetchMock);
    expect((await send()).message).toBe("Yêu cầu đã được tiếp nhận.");
    const [url, options] = fetchMock.mock.calls[0]!;
    expect(url).toBe(`${apiBase}/auth/${path}`);
    expect(options).toMatchObject({ method: "POST", credentials: "include", cache: "no-store" });
    expect(JSON.parse(options.body)).toEqual(expected);
  });

  it("supports a bodyless 204 logout response", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(authApi.logout()).resolves.toBeUndefined();
    expect(fetchMock.mock.calls[0]).toEqual([`${apiBase}/auth/logout`, expect.objectContaining({ method: "POST", credentials: "include" })]);
  });

  it("keeps actionable server errors and provides a readable network failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json({ detail: "Tên đăng nhập hoặc mật khẩu chưa đúng." }, 401)).mockRejectedValueOnce(new TypeError("Failed to fetch")));
    await expect(authApi.login("sample_lan", "wrong")).rejects.toThrow("Tên đăng nhập hoặc mật khẩu chưa đúng");
    await expect(authApi.session()).rejects.toThrow("Chưa kết nối được dịch vụ tài khoản");
  });

  it("rejects malformed identity replies instead of assigning an invalid account", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ enabled: true, user: { id: "account-a" } })));
    await expect(authApi.session()).rejects.toThrow("Chưa xác định được phiên đăng nhập");
  });
});
