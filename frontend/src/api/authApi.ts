import { apiBase } from "./apiBase";

export type AccountUser = { id: string; username: string; display_name: string };
export type AccountSession = { enabled: boolean; user: AccountUser | null };

export const authSessionEvent = "astrofi-account-session-change";

async function authRequest<T>(path: string, body?: object): Promise<T> {
  const response = await fetch(`${apiBase}/auth/${path}`, {
    method: body === undefined ? "GET" : "POST",
    credentials: "include",
    cache: "no-store",
    signal: AbortSignal.timeout(20_000),
    ...(body === undefined ? {} : {
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  }).catch(() => {
    throw new Error("Chưa kết nối được dịch vụ tài khoản. Vui lòng thử lại.");
  });
  if (response.status === 204) return undefined as T;
  const payload = await response.json().catch(() => null) as T | { detail?: unknown } | null;
  if (!response.ok || payload === null) {
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : null;
    throw new Error(typeof detail === "string" && detail.trim()
      ? detail
      : "Chưa thể xử lý yêu cầu tài khoản. Vui lòng thử lại.");
  }
  return payload as T;
}

function sessionRequest(path: string, body?: object): Promise<AccountSession> {
  return authRequest<AccountSession>(path, body).then((session) => {
    if (typeof session.enabled !== "boolean" || session.user !== null && (
      !session.user || typeof session.user.id !== "string" || !session.user.id ||
      typeof session.user.username !== "string" || typeof session.user.display_name !== "string"
    )) {
      throw new Error("Chưa xác định được phiên đăng nhập.");
    }
    return session;
  });
}

type Notice = { message: string };

export const authApi = {
  session: () => sessionRequest("session"),
  register: (username: string, password: string, passwordConfirmation: string) =>
    sessionRequest("register", { username, password, password_confirmation: passwordConfirmation }).then(session => {
      if (!session.enabled || !session.user) throw new Error("Chưa mở được phiên đăng nhập sau khi tạo tài khoản.");
      return session;
    }),
  login: (username: string, password: string) => sessionRequest("login", { username, password }),
  logout: () => authRequest<void>("logout", {}),
  changePassword: (currentPassword: string, password: string, passwordConfirmation: string) =>
    authRequest<Notice>("change-password", { current_password: currentPassword, password, password_confirmation: passwordConfirmation }),
};
