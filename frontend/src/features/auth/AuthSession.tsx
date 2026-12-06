import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Navigate, useLocation } from "react-router";

import { authApi, authSessionEvent, type AccountUser } from "../../api/authApi";
import { setConversationBrowserOwner } from "../../api/conversationApi";
import { loginPath } from "./authNavigation";
import "./auth.css";

type SessionState = { enabled: boolean | null; user: AccountUser | null };
type AuthContextValue = SessionState & {
  pending: boolean;
  error: string | null;
  refresh: () => Promise<void>;
  register: (username: string, password: string, passwordConfirmation: string) => Promise<void>;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  changePassword: (currentPassword: string, password: string, passwordConfirmation: string) => Promise<string>;
};

const AuthContext = createContext<AuthContextValue | undefined>(undefined);
const sessionStorageEventKey = "astrofi_account_changed";
const privateQueries = new Set([
  "conversation-history", "trace", "portfolio-private-session", "portfolio-overview",
  "portfolio-analysis", "portfolio-trading-session", "ssi-accounts", "ssi-shell-status", "chat-portfolio-accounts",
]);

function announceAccountChange() {
  try {
    localStorage.setItem(sessionStorageEventKey, globalThis.crypto.randomUUID());
  } catch { /* Tab synchronization is optional when storage is unavailable. */ }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient();
  const [state, setState] = useState<SessionState>({ enabled: null, user: null });
  const current = useRef(state);
  const [pending, setPending] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const version = useRef(0);
  const mutation = useRef<number | null>(null);

  const apply = useCallback((session: SessionState) => {
    const owner = session.user?.id ?? null;
    setConversationBrowserOwner(owner);
    if (current.current.user?.id !== session.user?.id) {
      client.removeQueries({ predicate: (query) => privateQueries.has(String(query.queryKey[0])) });
      window.dispatchEvent(new CustomEvent(authSessionEvent, { detail: { userId: owner } }));
    }
    current.current = session;
    setState(session);
  }, [client]);

  const refresh = useCallback(async () => {
    if (mutation.current !== null) return;
    const lookup = ++version.current;
    try {
      const session = await authApi.session();
      if (lookup !== version.current) return;
      apply(session);
      setError(null);
    } catch {
      if (lookup !== version.current) return;
      if (current.current.enabled !== false) apply({ enabled: null, user: null });
      setError("Chưa kiểm tra được phiên đăng nhập. Vui lòng thử lại.");
    } finally {
      if (lookup === version.current) setPending(false);
    }
  }, [apply]);

  useEffect(() => {
    void refresh();
    const onFocus = () => { void refresh(); };
    const onStorage = (event: StorageEvent) => {
      if (event.key !== sessionStorageEventKey) return;
      mutation.current = null;
      apply({ enabled: current.current.enabled, user: null });
      setPending(true);
      void refresh();
    };
    window.addEventListener("focus", onFocus);
    window.addEventListener("storage", onStorage);
    return () => {
      version.current += 1;
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("storage", onStorage);
    };
  }, [apply, refresh]);

  async function register(username: string, password: string, passwordConfirmation: string) {
    const operation = ++version.current;
    mutation.current = operation;
    try {
      const session = await authApi.register(username, password, passwordConfirmation);
      if (operation !== version.current) {
        await refresh();
        return;
      }
      apply(session);
      setError(null);
      announceAccountChange();
    } finally {
      if (operation === mutation.current) mutation.current = null;
      if (operation === version.current) setPending(false);
    }
  }

  async function login(username: string, password: string) {
    const operation = ++version.current;
    mutation.current = operation;
    try {
      const session = await authApi.login(username, password);
      if (operation !== version.current) {
        await refresh();
        return;
      }
      if (!session.user) throw new Error("Chưa mở được phiên đăng nhập.");
      apply(session);
      setError(null);
      announceAccountChange();
    } finally {
      if (operation === mutation.current) mutation.current = null;
      if (operation === version.current) setPending(false);
    }
  }

  async function logout() {
    const operation = ++version.current;
    mutation.current = operation;
    try {
      await authApi.logout();
      if (operation !== version.current) {
        await refresh();
        return;
      }
      apply({ enabled: current.current.enabled, user: null });
      setError(null);
      announceAccountChange();
    } finally {
      if (operation === mutation.current) mutation.current = null;
      if (operation === version.current) setPending(false);
    }
  }

  async function changePassword(currentPassword: string, password: string, passwordConfirmation: string) {
    const operation = ++version.current;
    mutation.current = operation;
    try {
      const result = await authApi.changePassword(currentPassword, password, passwordConfirmation);
      if (operation !== version.current) {
        await refresh();
        return result.message;
      }
      apply({ enabled: current.current.enabled, user: null });
      setError(null);
      announceAccountChange();
      return result.message;
    } finally {
      if (operation === mutation.current) mutation.current = null;
      if (operation === version.current) setPending(false);
    }
  }

  return <AuthContext.Provider value={{ ...state, pending, error, refresh, register, login, logout, changePassword }}>
    {children}
  </AuthContext.Provider>;
}

export function useAuth() {
  const value = useContext(AuthContext);
  if (!value) throw new Error("AuthProvider is missing");
  return value;
}

export function RequireAccount({ children }: { children: ReactNode }) {
  const auth = useAuth();
  const location = useLocation();
  if (auth.enabled === false || auth.user) return children;
  if (auth.pending) return <main className="page-shell auth-main">
    <p className="muted" role="status">Đang kiểm tra phiên đăng nhập…</p>
  </main>;
  if (auth.error) return <main className="page-shell auth-main">
    <section className="panel auth-card">
      <h1>Chưa thể mở phiên đăng nhập</h1>
      <p role="alert">{auth.error}</p>
      <button type="button" className="primary-button" onClick={() => void auth.refresh()}>Thử lại</button>
    </section>
  </main>;
  return <Navigate to={loginPath(location.pathname + location.search)} replace />;
}
