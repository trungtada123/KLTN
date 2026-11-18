import { apiBase } from "./apiBase";
import { assertPrivateSessionCurrent, ensurePrivateSession } from "./privateSession";

export type SavedTradingSession = {
  session_id: string;
  status: string;
  expires_at: string;
  attempts_remaining: number | null;
};

export async function restoreTradingSession(signal?: AbortSignal): Promise<SavedTradingSession | null> {
  const identity = await ensurePrivateSession();
  if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
  const response = await fetch(`${apiBase}/connections/ssi/trading/session`, {
    credentials: "include", signal, cache: "no-store",
  });
  assertPrivateSessionCurrent(identity);
  if (response.status === 404) return null;
  if (!response.ok) {
    throw new Error("Chưa kiểm tra được phiên SSI đã lưu. Bạn có thể tải lại trạng thái.");
  }
  const session = await response.json() as SavedTradingSession;
  assertPrivateSessionCurrent(identity);
  if (!session.session_id || !Number.isFinite(Date.parse(session.expires_at)) ||
      Date.parse(session.expires_at) <= Date.now() || session.status !== "authenticated") {
    return null;
  }
  sessionStorage.setItem("ssiTradingSessionId", session.session_id);
  return session;
}
