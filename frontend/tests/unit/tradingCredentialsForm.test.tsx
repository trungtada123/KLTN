import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TradingCredentialsForm } from "../../src/features/connections/TradingCredentialsForm";

afterEach(() => vi.unstubAllGlobals());

describe("private SSI Trading connection", () => {
  it("offers reuse and an explicit edit action for an account's saved keys", () => {
    const markup = renderToStaticMarkup(createElement(TradingCredentialsForm, {
      accountMode: true,
      configured: true,
      encryptionConfigured: true,
      onSave: async () => undefined,
    }));
    expect(markup).toContain("Đã lưu kết nối SSI của bạn");
    expect(markup).toContain("Đổi khóa SSI");
    expect(markup).not.toContain("<input");
    expect(markup).not.toContain("phiên riêng của trình duyệt này");
  });

  it("asks for masked keys once when the signed-in account has no saved connection", () => {
    const markup = renderToStaticMarkup(createElement(TradingCredentialsForm, {
      accountMode: true,
      configured: false,
      encryptionConfigured: true,
      onSave: async () => undefined,
    }));
    expect(markup.match(/type="password"/g)).toHaveLength(2);
    expect(markup).toContain("lưu theo tài khoản Astro Fi của bạn");
    expect(markup).not.toContain("Đã lưu kết nối SSI của bạn");
  });

  it("provides masked key inputs and explains the separate OTP action", () => {
    const markup = renderToStaticMarkup(createElement(TradingCredentialsForm, {
      configured: false,
      encryptionConfigured: true,
      onSave: async () => undefined,
    }));
    expect(markup.match(/type="password"/g)).toHaveLength(2);
    expect(markup).toContain("autoComplete=\"off\"");
    expect(markup).toContain("Lưu kết nối Trading");
    expect(markup).toContain("Sau khi lưu, bấm");
    expect(markup).toContain("phiên riêng của trình duyệt này");
  });

  it("does not enable credential saving before the server has encryption configured", () => {
    const markup = renderToStaticMarkup(createElement(TradingCredentialsForm, {
      configured: false,
      encryptionConfigured: false,
      onSave: async () => undefined,
    }));
    expect(markup).toContain("bật mã hóa thông tin kết nối");
    expect(markup).toContain("disabled=\"\">Lưu kết nối Trading");
    expect(markup).toMatch(/id="ssi-trading-api-key"[^>]*disabled=""/);
    expect(markup).toMatch(/id="ssi-trading-api-secret"[^>]*disabled=""/);
    expect(markup).toMatch(/id="ssi-trading-consumer-id"[^>]*disabled=""/);
  });

  it("saves only to the current browser owner's vault without requesting OTP", async () => {
    vi.resetModules();
    const fetchMock = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({
      actor_id: "connection-owner", expires_at: "2099-01-01T00:00:00Z", kind: "browser_session",
    }))).mockResolvedValueOnce(new Response(JSON.stringify({
      service: "trading", configured: true, fingerprint: "redacted-fingerprint", encryption_configured: true,
    })));
    vi.stubGlobal("fetch", fetchMock);
    const { saveTradingCredentials } = await import("../../src/features/connections/ConnectionsPage");
    const controller = new AbortController();

    const status = await saveTradingCredentials({ api_key: "fake-test-key", api_secret: "fake-test-secret" }, controller.signal);

    expect(status.configured).toBe(true);
    expect(fetchMock.mock.calls).toHaveLength(2);
    const [url, request] = fetchMock.mock.calls[1]!;
    expect(url).toContain("/connections/ssi/credentials/trading");
    expect(request).toMatchObject({ method: "PUT", credentials: "include", signal: controller.signal });
    expect(JSON.parse(request.body)).toEqual({ api_key: "fake-test-key", api_secret: "fake-test-secret" });
    expect(new Headers(request.headers).has("X-User-ID")).toBe(false);
    expect(fetchMock.mock.calls.some(([path]) => String(path).includes("/trading/sessions"))).toBe(false);
  });
});
