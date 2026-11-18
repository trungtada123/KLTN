import { apiBase } from "./apiBase";
import { authSessionEvent } from "./authApi";

export type PrivateSession = {
  actor_id: string;
  expires_at: string;
  kind: "browser_session";
};

const actorStorageKey = "astroFiPrivateActor";
const sharedActorStorageKey = "astroFiPrivateBrowserActor";
export const privateSessionEvent = "astro-fi-private-session";
let pendingSession: Promise<PrivateSession> | null = null;
let activeSession: PrivateSession | null = null;
let sessionVersion = 0;

export function rememberedPrivateActor(): string {
  return typeof window === "undefined" ? "" : sessionStorage.getItem(actorStorageKey) ?? "";
}

function rememberSession(session: PrivateSession) {
  const previousSessionActor = activeSession?.actor_id;
  activeSession = session;
  if (typeof window !== "undefined") {
    const previousActor = sessionStorage.getItem(actorStorageKey);
    if (previousActor !== session.actor_id) {
      sessionStorage.removeItem("ssiTradingSessionId");
    }
    sessionStorage.setItem(actorStorageKey, session.actor_id);
    localStorage.setItem(sharedActorStorageKey, session.actor_id);
    if (previousActor !== session.actor_id || previousSessionActor && previousSessionActor !== session.actor_id) {
      window.dispatchEvent(new Event(privateSessionEvent));
    }
  }
  return session;
}

function clearLocalSession() {
  sessionVersion += 1;
  activeSession = null;
  pendingSession = null;
  if (typeof window !== "undefined") {
    sessionStorage.removeItem("ssiTradingSessionId");
    sessionStorage.removeItem(actorStorageKey);
    window.dispatchEvent(new Event(privateSessionEvent));
  }
}

if (typeof window !== "undefined") {
  window.addEventListener(authSessionEvent, clearLocalSession);
  window.addEventListener("storage", (event) => {
    if (event.key === sharedActorStorageKey && event.newValue !== activeSession?.actor_id) {
      clearLocalSession();
    }
  });
}

export function assertPrivateSessionCurrent(session: PrivateSession): void {
  const currentSharedActor = typeof window === "undefined" ? session.actor_id : localStorage.getItem(sharedActorStorageKey);
  if (activeSession?.actor_id !== session.actor_id || currentSharedActor !== session.actor_id) {
    throw new Error("Phiên riêng đã thay đổi. Hãy chọn lại danh mục.");
  }
}

export function ensurePrivateSession(force = false): Promise<PrivateSession> {
  if (!force && activeSession && Date.parse(activeSession.expires_at) > Date.now()) {
    return Promise.resolve(activeSession);
  }
  if (pendingSession) return pendingSession;
  const requestVersion = sessionVersion;
  const request = fetch(`${apiBase}/identity/session`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }).then(async (response) => {
    if (!response.ok) throw new Error("Chưa mở được phiên Danh mục. Bạn có thể thử lại.");
    const session = await response.json() as PrivateSession;
    if (!session.actor_id || !Number.isFinite(Date.parse(session.expires_at))) {
      throw new Error("Phiên Danh mục chưa hợp lệ.");
    }
    if (requestVersion !== sessionVersion) throw new Error("Phiên riêng đã thay đổi. Hãy thử mở lại danh mục.");
    return rememberSession(session);
  }).finally(() => { if (pendingSession === request) pendingSession = null; });
  pendingSession = request;
  return pendingSession;
}

export async function endPrivateSession(): Promise<void> {
  const response = await fetch(`${apiBase}/identity/session`, {
    method: "DELETE",
    credentials: "include",
  });
  if (!response.ok && response.status !== 401) {
    throw new Error("Chưa kết thúc được phiên. Hãy thử lại.");
  }
  clearLocalSession();
  if (typeof window !== "undefined") {
    localStorage.setItem(sharedActorStorageKey, "");
  }
}

export function isPrivatePath(path: string): boolean {
  return path.startsWith("/portfolio/")
    || path.startsWith("/connections/ssi/trading/")
    || path.startsWith("/connections/ssi/credentials/trading")
    || path === "/connections/ssi/live-status";
}
