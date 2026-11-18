const defaultNext = "/chat";
const appOrigin = "https://astrofi.invalid";
const allowedPaths = new Set(["/", "/chat", "/market", "/news", "/portfolio", "/connections", "/backtest", "/account"]);

export function safeAuthNext(value: string | null): string {
  if (!value?.startsWith("/") || value.startsWith("//") || value.includes("\\")) return defaultNext;
  try {
    const url = new URL(value, appOrigin);
    if (url.origin !== appOrigin || url.hash) return defaultNext;
    if (!allowedPaths.has(url.pathname) && !/^\/asset\/[A-Z0-9]{3,8}$/i.test(url.pathname)) return defaultNext;
    return url.pathname + url.search;
  } catch {
    return defaultNext;
  }
}

export function loginPath(next: string) {
  return `/login?${new URLSearchParams({ next: safeAuthNext(next) }).toString()}`;
}
