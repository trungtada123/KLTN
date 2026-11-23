import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Clock3,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";

import { apiBase } from "../../api/apiBase";
import { assertPrivateSessionCurrent, ensurePrivateSession, isPrivatePath, privateSessionEvent, rememberedPrivateActor } from "../../api/privateSession";
import { AccessibleDialog } from "../../components/AccessibleDialog";
import { TradingCredentialsForm, type TradingCredentials } from "./TradingCredentialsForm";
import { restoreTradingSession } from "../../api/ssiSessionApi";
import { useAuth } from "../auth/AuthSession";
import { loginPath } from "../auth/authNavigation";

type Service = "fcdata" | "trading";
type ConnectionStatus = {
  service: Service;
  configured: boolean;
  fingerprint: string | null;
  encryption_configured: boolean;
};
type LiveStatus = {
  live_enabled: boolean;
  mapping_configured: boolean;
  mapping_error: string | null;
  fcdata_configured: boolean;
  trading_configured: boolean;
  trading_configured_from_env?: boolean;
  ready_for_fcdata: boolean;
  ready_for_trading: boolean;
};
type Session = {
  session_id: string;
  status: string;
  expires_at: string;
  attempts_remaining: number | null;
};
type Notice = { tone: "info" | "success" | "warning" | "error"; text: string };
type RequestLoadState = "loading" | "loaded" | "error";
type VerifyState = "idle" | "verifying" | "error" | "unknown";
type PendingRequest = {
  controller: AbortController;
  timeoutId: number;
  timedOut: boolean;
};

const REQUEST_TIMEOUT_MS = 25_000;

class ApiRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiRequestError";
  }
}

function beginRequest(): PendingRequest {
  const controller = new AbortController();
  const pending: PendingRequest = {
    controller,
    timeoutId: 0,
    timedOut: false,
  };
  pending.timeoutId = window.setTimeout(() => {
    pending.timedOut = true;
    controller.abort();
  }, REQUEST_TIMEOUT_MS);
  return pending;
}

function finishRequest(ref: { current: PendingRequest | null }, pending: PendingRequest) {
  window.clearTimeout(pending.timeoutId);
  if (ref.current === pending) ref.current = null;
}

function cancelRequest(ref: { current: PendingRequest | null }) {
  const pending = ref.current;
  if (!pending) return;
  window.clearTimeout(pending.timeoutId);
  pending.controller.abort();
  ref.current = null;
}

async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("Content-Type", "application/json");
  const privateRequest = isPrivatePath(path);
  const privateSession = privateRequest ? await ensurePrivateSession() : null;
  if (!privateRequest) headers.set("X-User-ID", "demo-user");
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    headers,
    credentials: privateRequest ? "include" : "same-origin",
  });
  if (privateSession) assertPrivateSessionCurrent(privateSession);
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    const detail = typeof body?.detail === "string" ? body.detail : `Request failed (${response.status})`;
    throw new ApiRequestError(detail, response.status);
  }
  const data = (response.status === 204 ? undefined : await response.json()) as T;
  if (privateSession) assertPrivateSessionCurrent(privateSession);
  return data;
}

export function saveTradingCredentials(credentials: TradingCredentials, signal?: AbortSignal): Promise<ConnectionStatus> {
  return jsonRequest<ConnectionStatus>("/connections/ssi/credentials/trading", {
    method: "PUT",
    body: JSON.stringify(credentials),
    signal,
  });
}

function formatDateTime(value: string): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "không đọc được thời hạn";
  return date.toLocaleString("vi-VN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Ho_Chi_Minh" });
}

function credentialPresentation(
  requestState: RequestLoadState,
  status: ConnectionStatus | undefined,
) {
  if (status) {
    return status.configured
      ? { label: "Đã cấu hình", tone: "configured" }
      : { label: "Chưa cấu hình", tone: "missing" };
  }
  if (requestState === "loading") return { label: "Đang tải", tone: "neutral" };
  if (requestState === "error") return { label: "Không tải được", tone: "error" };
  return { label: "Chưa có thông tin", tone: "neutral" };
}

function isAuthenticated(session: Session | null): boolean {
  return session?.status === "authenticated" || session?.status === "authenticated_fixture";
}

function sessionPresentation(session: Session, verifyState: VerifyState) {
  if (verifyState === "unknown") return { label: "Kết quả chưa rõ", tone: "warning" };
  if (session.status === "otp_required") return { label: "Chờ nhập OTP", tone: "warning" };
  if (session.status === "authenticated") return { label: "Đã xác thực SSI", tone: "success" };
  if (session.status === "authenticated_fixture") return { label: "Phiên thử nghiệm", tone: "neutral" };
  if (session.status === "expired") return { label: "Phiên hết hạn", tone: "warning" };
  if (session.status === "locked") return { label: "Đã khóa lượt thử", tone: "error" };
  return { label: "Phiên chưa xác nhận", tone: "neutral" };
}

export function ConnectionsPage() {
  const auth = useAuth();
  const accountUserId = auth.user?.id;
  const [statuses, setStatuses] = useState<Partial<Record<Service, ConnectionStatus>>>({});
  const [liveStatus, setLiveStatus] = useState<LiveStatus | null>(null);
  const [requestLoadState, setRequestLoadState] = useState<RequestLoadState>("loading");
  const [requestLoadMessage, setRequestLoadMessage] = useState("");
  const [notice, setNotice] = useState<Notice | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [sessionStarting, setSessionStarting] = useState(false);
  const [credentialsSaving, setCredentialsSaving] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [otpDialogOpen, setOtpDialogOpen] = useState(false);
  const [otp, setOtp] = useState("");
  const [verifyState, setVerifyState] = useState<VerifyState>("idle");
  const [verifyMessage, setVerifyMessage] = useState("");

  const otpInputRef = useRef<HTMLInputElement>(null);
  const resumeOtpRef = useRef<HTMLButtonElement>(null);
  const startSessionButtonRef = useRef<HTMLButtonElement>(null);
  const refreshRequestRef = useRef<PendingRequest | null>(null);
  const sessionRequestRef = useRef<PendingRequest | null>(null);
  const verifyRequestRef = useRef<PendingRequest | null>(null);
  const refreshGenerationRef = useRef(0);
  const sessionGenerationRef = useRef(0);
  const verifyGenerationRef = useRef(0);
  const privateActorRef = useRef(rememberedPrivateActor());

  const refresh = useCallback(async () => {
    if (refreshRequestRef.current) return;
    const pending = beginRequest();
    refreshRequestRef.current = pending;
    const generation = ++refreshGenerationRef.current;
    setRequestLoadState("loading");
    setRequestLoadMessage("");
    try {
      if (auth.enabled !== false && !accountUserId) {
        const fcdata = await jsonRequest<ConnectionStatus>("/connections/ssi/credentials/fcdata", { signal: pending.controller.signal });
        if (pending.controller.signal.aborted || generation !== refreshGenerationRef.current) return;
        setStatuses({ fcdata });
        setLiveStatus(null);
        setSession(null);
        setRequestLoadState("loaded");
        return;
      }
      const [fcdata, trading, live] = await Promise.all([
        jsonRequest<ConnectionStatus>("/connections/ssi/credentials/fcdata", { signal: pending.controller.signal }),
        jsonRequest<ConnectionStatus>("/connections/ssi/credentials/trading", { signal: pending.controller.signal }),
        jsonRequest<LiveStatus>("/connections/ssi/live-status", { signal: pending.controller.signal }),
      ]);
      const saved = auth.enabled ? await restoreTradingSession(pending.controller.signal) : null;
      if (pending.controller.signal.aborted || generation !== refreshGenerationRef.current) return;
      setStatuses({ fcdata, trading });
      setLiveStatus(live);
      if (auth.enabled) setSession(saved);
      setRequestLoadState("loaded");
    } catch {
      if (generation !== refreshGenerationRef.current) return;
      if (pending.controller.signal.aborted && !pending.timedOut) return;
      setRequestLoadState("error");
      setRequestLoadMessage(
        pending.timedOut
          ? "Quá thời gian chờ khi tải trạng thái SSI. Hãy thử tải lại."
          : "Không thể tải trạng thái kết nối SSI. Hãy kiểm tra kết nối rồi thử lại.",
      );
    } finally {
      finishRequest(refreshRequestRef, pending);
    }
  }, [auth.enabled, accountUserId]);

  useEffect(() => {
    void refresh();
    return () => {
      refreshGenerationRef.current += 1;
      sessionGenerationRef.current += 1;
      verifyGenerationRef.current += 1;
      cancelRequest(refreshRequestRef);
      cancelRequest(sessionRequestRef);
      cancelRequest(verifyRequestRef);
    };
  }, [refresh]);

  useEffect(() => {
    function resetPrivateConnection() {
      const nextActor = rememberedPrivateActor();
      const previousActor = privateActorRef.current;
      privateActorRef.current = nextActor;
      if (!previousActor || previousActor === nextActor) return;
      refreshGenerationRef.current += 1;
      sessionGenerationRef.current += 1;
      verifyGenerationRef.current += 1;
      cancelRequest(refreshRequestRef);
      cancelRequest(sessionRequestRef);
      cancelRequest(verifyRequestRef);
      setStatuses((current) => ({ fcdata: current.fcdata }));
      setLiveStatus(null);
      setSession(null);
      setSessionStarting(false);
      setCredentialsSaving(false);
      setOtpDialogOpen(false);
      setOtp("");
      setVerifyState("idle");
      setVerifyMessage("");
      setNotice({ tone: "info", text: "Phiên riêng đã thay đổi. Kết nối SSI sẽ được kiểm tra lại cho phiên hiện tại." });
      void refresh();
    }
    window.addEventListener(privateSessionEvent, resetPrivateConnection);
    return () => window.removeEventListener(privateSessionEvent, resetPrivateConnection);
  }, [refresh]);

  const pendingSessionId = session?.status === "otp_required" ? session.session_id : null;
  const pendingSessionExpiry = session?.status === "otp_required" ? session.expires_at : null;
  useEffect(() => {
    if (!pendingSessionId || !pendingSessionExpiry) return;
    const expiresAt = new Date(pendingSessionExpiry).getTime();
    if (!Number.isFinite(expiresAt)) return;
    const expireSession = () => {
      verifyGenerationRef.current += 1;
      cancelRequest(verifyRequestRef);
      setSession((current) =>
        current?.session_id === pendingSessionId && current.status === "otp_required"
          ? { ...current, status: "expired", attempts_remaining: null }
          : current,
      );
      setOtpDialogOpen(false);
      setVerifyState("idle");
      setOtp("");
      setVerifyMessage("");
      setNotice({ tone: "warning", text: "Phiên OTP đã đến thời hạn hết hiệu lực do SSI trả về." });
    };
    const remaining = expiresAt - Date.now();
    if (remaining <= 0) {
      expireSession();
      return;
    }
    const timer = window.setTimeout(expireSession, remaining);
    return () => window.clearTimeout(timer);
  }, [pendingSessionId, pendingSessionExpiry]);

  async function startSession() {
    if (sessionRequestRef.current || statuses.trading?.configured !== true) return;
    const pending = beginRequest();
    sessionRequestRef.current = pending;
    const generation = ++sessionGenerationRef.current;
    setSessionStarting(true);
    setNotice(null);
    setOtp("");
    setVerifyState("idle");
    setVerifyMessage("");
    try {
      const result = await jsonRequest<Session>("/connections/ssi/trading/sessions", {
        method: "POST",
        signal: pending.controller.signal,
      });
      if (pending.controller.signal.aborted || generation !== sessionGenerationRef.current) return;
      setSession(result);
      setOtpDialogOpen(result.status === "otp_required");
      if (result.status !== "otp_required") {
        setNotice({
          tone: "info",
          text: `SSI trả về trạng thái “${result.status}”. Trạng thái cấu hình không xác nhận dữ liệu realtime đang chạy.`,
        });
      }
    } catch (error) {
      if (generation !== sessionGenerationRef.current) return;
      if (pending.controller.signal.aborted && !pending.timedOut) return;
      setNotice({
        tone: "error",
        text: pending.timedOut
          ? "Quá thời gian chờ khi mở phiên. SSI có thể vẫn đang xử lý yêu cầu; hãy kiểm tra trạng thái trước khi thử lại."
          : error instanceof ApiRequestError
            ? error.message
            : "Không thể bắt đầu phiên Trading. Hãy thử lại sau.",
      });
    } finally {
      if (generation === sessionGenerationRef.current) setSessionStarting(false);
      finishRequest(sessionRequestRef, pending);
    }
  }

  function openOtpDialog() {
    if (!session || session.status !== "otp_required" || verifyState === "unknown") return;
    setNotice(null);
    setOtpDialogOpen(true);
  }

  function closeOtpDialog() {
    const wasVerifying = verifyState === "verifying";
    const resultWasUnknown = verifyState === "unknown";
    if (wasVerifying) {
      verifyGenerationRef.current += 1;
      cancelRequest(verifyRequestRef);
      setVerifyState("unknown");
      setSession((current) => current ? { ...current, attempts_remaining: null } : current);
      setVerifyMessage("Đã dừng chờ trên trang này. SSI có thể vẫn xử lý yêu cầu đã gửi; không gửi lại mã trong phiên này.");
      setNotice({
        tone: "warning",
        text: session
          ? `SSI có thể vẫn xử lý lần xác thực đã gửi. Phiên hiện tại hết hạn lúc ${formatDateTime(session.expires_at)}; không thể xác nhận kết quả từ trang này.`
          : "SSI có thể vẫn xử lý lần xác thực đã gửi; không thể xác nhận kết quả từ trang này.",
      });
    } else if (resultWasUnknown) {
      setNotice({
        tone: "warning",
        text: session
          ? `Kết quả xác thực vẫn chưa rõ. SSI có thể đã xử lý yêu cầu; phiên hết hạn lúc ${formatDateTime(session.expires_at)}.`
          : "Kết quả xác thực vẫn chưa rõ. SSI có thể đã xử lý yêu cầu.",
      });
    } else {
      setVerifyState("idle");
      setVerifyMessage("");
    }
    setOtp("");
    setOtpDialogOpen(false);
  }

  async function verifyOtp(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || session.status !== "otp_required" || verifyRequestRef.current || verifyState === "unknown") return;
    const code = otp;
    if (!/^\d{4,8}$/.test(code)) {
      setVerifyState("error");
      setVerifyMessage("Nhập mã OTP gồm từ 4 đến 8 chữ số.");
      return;
    }
    const currentSession = session;
    const pending = beginRequest();
    verifyRequestRef.current = pending;
    const generation = ++verifyGenerationRef.current;
    setVerifyState("verifying");
    setVerifyMessage("");
    setNotice(null);
    try {
      const result = await jsonRequest<Session>(
        `/connections/ssi/trading/sessions/${currentSession.session_id}/otp`,
        {
          method: "POST",
          body: JSON.stringify({ otp: code }),
          signal: pending.controller.signal,
        },
      );
      if (pending.controller.signal.aborted || generation !== verifyGenerationRef.current) return;
      setSession(result);
      setOtp("");
      if (result.status === "authenticated" || result.status === "authenticated_fixture") {
        let sessionStored = true;
        try {
          window.sessionStorage.setItem("ssiTradingSessionId", result.session_id);
        } catch {
          sessionStored = false;
        }
        setOtpDialogOpen(false);
        setVerifyState("idle");
        setVerifyMessage("");
        if (result.status === "authenticated") {
          setNotice({
            tone: sessionStored ? "success" : "warning",
            text: `SSI đã xác thực phiên Trading. Trạng thái này không xác nhận luồng dữ liệu realtime đang hoạt động.${sessionStored ? "" : " Trình duyệt không lưu được phiên để dùng khi mở Danh mục."}`,
          });
        } else {
          setNotice({
            tone: "info",
            text: `Máy chủ đã mở phiên Trading thử nghiệm. Đây chưa phải phiên SSI live.${sessionStored ? "" : " Trình duyệt không lưu được phiên để dùng khi mở Danh mục."}`,
          });
        }
      } else if (result.status === "otp_required") {
        setVerifyState("error");
        setVerifyMessage("SSI chưa xác nhận phiên. Hãy kiểm tra mã hiện tại rồi thử lại.");
      } else {
        setOtpDialogOpen(false);
        setVerifyState("idle");
        setVerifyMessage("");
        setNotice({
          tone: "warning",
          text: `SSI trả về trạng thái “${result.status}”. Phiên hết hạn lúc ${formatDateTime(result.expires_at)}.`,
        });
      }
    } catch (error) {
      if (generation !== verifyGenerationRef.current) return;
      if (pending.timedOut) {
        setVerifyState("unknown");
        setSession((current) => current ? { ...current, attempts_remaining: null } : current);
        setOtp("");
        setVerifyMessage("SSI chưa trả kết quả trong 25 giây. Yêu cầu có thể vẫn được xử lý; trang chưa thể xác nhận phiên đã mở hay chưa.");
        return;
      }
      if (pending.controller.signal.aborted) return;
      setVerifyState("error");
      setOtp("");
      setSession((current) => {
        if (!current || current.session_id !== currentSession.session_id) return current;
        const detail = error instanceof ApiRequestError ? error.message.toLowerCase() : "";
        const status = detail.includes("expired")
          ? "expired"
          : detail.includes("too many otp")
            ? "locked"
            : current.status;
        return { ...current, status, attempts_remaining: null };
      });
      setVerifyMessage(
        error instanceof ApiRequestError
          ? error.message
          : "Không thể xác thực lúc này. Hãy kiểm tra kết nối rồi thử lại.",
      );
    } finally {
      finishRequest(verifyRequestRef, pending);
    }
  }

  async function savePrivateTradingCredentials(credentials: TradingCredentials, signal: AbortSignal) {
    setCredentialsSaving(true);
    try {
      const configured = await saveTradingCredentials(credentials, signal);
      if (signal.aborted) return;
      sessionGenerationRef.current += 1;
      verifyGenerationRef.current += 1;
      cancelRequest(sessionRequestRef);
      cancelRequest(verifyRequestRef);
      setSession(null);
      setSessionStarting(false);
      setOtp("");
      setOtpDialogOpen(false);
      setVerifyState("idle");
      setVerifyMessage("");
      sessionStorage.removeItem("ssiTradingSessionId");
      setStatuses((current) => ({ ...current, trading: configured }));
      setNotice({ tone: "success", text: auth.enabled ? "Đã lưu khóa SSI cho tài khoản của bạn. Bạn có thể bắt đầu xác thực OTP." : "Đã lưu khóa Trading cho phiên riêng. Bạn có thể bắt đầu xác thực OTP." });
      await refresh();
    } finally {
      if (!signal.aborted) setCredentialsSaving(false);
    }
  }

  async function disconnectTrading() {
    if (disconnecting) return;
    setDisconnecting(true);
    try {
      await jsonRequest<void>("/connections/ssi/credentials/trading", { method: "DELETE" });
      sessionGenerationRef.current += 1;
      verifyGenerationRef.current += 1;
      cancelRequest(sessionRequestRef);
      cancelRequest(verifyRequestRef);
      setSession(null);
      setSessionStarting(false);
      setOtp("");
      setOtpDialogOpen(false);
      setVerifyState("idle");
      setVerifyMessage("");
      sessionStorage.removeItem("ssiTradingSessionId");
      window.dispatchEvent(new Event(privateSessionEvent));
      setNotice({ tone: "success", text: "Đã ngắt kết nối SSI và thu hồi các phiên SSI đã lưu trong Astro Fi." });
      await refresh();
    } catch (error) {
      setNotice({ tone: "error", text: error instanceof Error ? error.message : "Chưa ngắt được SSI. Vui lòng thử lại." });
    } finally {
      setDisconnecting(false);
    }
  }

  const fcdataCredential = credentialPresentation(requestLoadState, statuses.fcdata);
  const tradingCredential = credentialPresentation(requestLoadState, statuses.trading);
  const sessionStatus = session ? sessionPresentation(session, verifyState) : null;
  const canStartSession = statuses.trading?.configured === true
    && requestLoadState !== "loading"
    && !sessionStarting
    && !credentialsSaving
    && !disconnecting
    && !sessionRequestRef.current
    && session?.status !== "otp_required";

  return (
    <main className="page-shell connections-page" aria-labelledby="connections-page-title">
      <header className="connections-header">
        <div>
          <p className="section-kicker">Tài khoản &amp; dữ liệu</p>
          <h1 id="connections-page-title">Kết nối SSI</h1>
          <p className="connections-lede">
            Dữ liệu giá FCData dùng cấu hình chung của hệ thống. Xác thực SSI Trading để đọc tiểu khoản và danh mục.
          </p>
        </div>
        <button
          className="connections-refresh"
          type="button"
          onClick={() => void refresh()}
          disabled={requestLoadState === "loading"}
        >
          <RefreshCw size={16} aria-hidden="true" />
          {requestLoadState === "loading" ? "Đang tải" : "Làm mới trạng thái"}
        </button>
      </header>

      {requestLoadState === "error" && (
        <div className="connections-notice connections-notice-error" role="alert">
          <AlertCircle size={18} aria-hidden="true" />
          <span>{requestLoadMessage}{Object.keys(statuses).length > 0 ? " Thông tin hiện trên trang là lần tải trước." : ""}</span>
          <button type="button" className="connections-inline-button" onClick={() => void refresh()}>
            Thử lại
          </button>
        </div>
      )}
      {requestLoadState === "loading" && Object.keys(statuses).length === 0 && (
        <p className="connections-loading" role="status">Đang đọc trạng thái cấu hình từ máy chủ…</p>
      )}
      {requestLoadState === "loading" && Object.keys(statuses).length > 0 && (
        <p className="connections-loading" role="status">Đang cập nhật trạng thái; thông tin hiện tại là lần tải trước.</p>
      )}
      {notice && (
        <div className={`connections-notice connections-notice-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>
          {notice.tone === "success" ? <CheckCircle2 size={18} aria-hidden="true" /> : <AlertCircle size={18} aria-hidden="true" />}
          <span>{notice.text}</span>
        </div>
      )}
      {liveStatus?.mapping_error && (
        <div className="connections-notice connections-notice-warning" role="status">
          <AlertCircle size={18} aria-hidden="true" />
          <span>Mapping kết nối SSI phía máy chủ chưa hợp lệ. Cấu hình live chưa đủ điều kiện.</span>
        </div>
      )}

      <div className="connections-sections" aria-busy={requestLoadState === "loading"}>
        <section className="connections-section" aria-labelledby="connections-market-title">
          <div className="connections-section-header">
            <div className="connections-section-title">
              <span className="connections-section-icon" aria-hidden="true"><ActivityIcon /></span>
              <div>
                <h2 id="connections-market-title">Dữ liệu thị trường · SSI FCData</h2>
                <p>Dùng cho giá và thông tin chứng khoán qua API thị trường.</p>
              </div>
            </div>
            <span className={`connections-status connections-status-${fcdataCredential.tone}`}>
              {fcdataCredential.label}
            </span>
          </div>

          <dl className="connections-facts">
            <div>
              <dt>Cấu hình FCData</dt>
              <dd>{fcdataCredential.label}</dd>
            </div>
            <div>
              <dt>Chế độ SSI live</dt>
              <dd>{liveStatus ? (liveStatus.live_enabled ? "Đang bật" : "Đang tắt") : "Chưa tải được"}</dd>
            </div>
            <div>
              <dt>Điều kiện cấu hình live</dt>
              <dd>
                {liveStatus
                  ? liveStatus.ready_for_fcdata ? "Đủ điều kiện cấu hình" : "Còn thiếu điều kiện"
                  : "Chưa tải được"}
              </dd>
            </div>
          </dl>
          <p className="connections-section-note">
            Trạng thái cấu hình không xác nhận phiên FCData đang mở hoặc luồng dữ liệu đang hoạt động. Khóa API do quản trị viên cấu hình phía máy chủ.
          </p>
        </section>

        <section className="connections-section" aria-labelledby="connections-trading-title">
          <div className="connections-section-header">
            <div className="connections-section-title">
              <span className="connections-section-icon" aria-hidden="true"><ShieldCheck size={20} /></span>
              <div>
                <h2 id="connections-trading-title">Tài khoản · SSI Trading</h2>
                <p>Dùng OTP để mở phiên đọc thông tin tài khoản và danh mục.</p>
              </div>
            </div>
            {sessionStatus && (
              <span className={`connections-status connections-status-${sessionStatus.tone}`}>
                {sessionStatus.label}
              </span>
            )}
          </div>

          {auth.enabled !== false && !auth.user ? (
            <div className="connections-session-empty">
              <p>Đăng nhập Astro Fi để lưu kết nối SSI và xem danh mục của bạn.</p>
              <Link className="connections-portfolio-link" to={loginPath("/connections")}>Đăng nhập <ArrowRight size={15} aria-hidden="true" /></Link>
            </div>
          ) : <>
          <dl className="connections-facts">
            <div>
              <dt>Khóa SSI Trading</dt>
              <dd>{tradingCredential.label}</dd>
            </div>
            <div>
              <dt>Chế độ SSI live</dt>
              <dd>{liveStatus ? (liveStatus.live_enabled ? "Đang bật" : "Đang tắt") : "Chưa tải được"}</dd>
            </div>
            <div>
              <dt>Điều kiện cấu hình live</dt>
              <dd>
                {liveStatus
                  ? liveStatus.ready_for_trading ? "Đủ điều kiện cấu hình" : "Còn thiếu điều kiện"
                  : "Chưa tải được"}
              </dd>
            </div>
          </dl>

          {liveStatus?.trading_configured_from_env ? (
            <p className="connections-section-note">
              Đã nạp khóa SSI Trading từ cấu hình máy. Bấm bắt đầu xác thực để nhập OTP.
            </p>
          ) : (
            <TradingCredentialsForm
              accountMode={auth.enabled === true}
              configured={statuses.trading?.configured === true}
              encryptionConfigured={statuses.trading?.encryption_configured === true}
              onSave={savePrivateTradingCredentials}
            />
          )}

          {session && (
            <div className={`connections-session-state connections-session-${sessionStatus?.tone ?? "neutral"}`} role="status">
              {session.status === "authenticated" ? <CheckCircle2 size={18} aria-hidden="true" /> : <Clock3 size={18} aria-hidden="true" />}
              <div>
                <strong>{sessionStatus?.label}</strong>
                {session.status === "authenticated" && (
                  <p>Phiên SSI đã xác thực, hết hạn lúc <time dateTime={session.expires_at}>{formatDateTime(session.expires_at)}</time>.</p>
                )}
                {session.status === "authenticated_fixture" && (
                  <p>Phiên thử nghiệm do máy chủ mở, hết hạn lúc <time dateTime={session.expires_at}>{formatDateTime(session.expires_at)}</time>. Đây chưa phải phiên SSI live.</p>
                )}
                {session.status === "otp_required" && verifyState === "unknown" && (
                  <p>SSI có thể vẫn xử lý yêu cầu đã gửi. Không thể xác nhận kết quả từ trang này; phiên hết hạn lúc <time dateTime={session.expires_at}>{formatDateTime(session.expires_at)}</time>.</p>
                )}
                {session.status === "otp_required" && verifyState !== "unknown" && (
                  <>
                    <p>Phiên chờ OTP, hết hạn lúc <time dateTime={session.expires_at}>{formatDateTime(session.expires_at)}</time>.</p>
                    <button ref={resumeOtpRef} type="button" className="connections-inline-button" onClick={openOtpDialog}>
                      Tiếp tục nhập OTP <ArrowRight size={14} aria-hidden="true" />
                    </button>
                  </>
                )}
                {session.status === "expired" && <p>Phiên không còn hiệu lực. Bạn có thể bắt đầu phiên mới nếu cấu hình đã sẵn sàng.</p>}
                {session.status === "locked" && <p>SSI đã khóa lượt thử của phiên này. Hãy bắt đầu lại sau khi kiểm tra phương thức OTP.</p>}
              </div>
            </div>
          )}
          {!session && requestLoadState === "loaded" && (
            <p className="connections-session-empty">Chưa tạo phiên xác thực Trading trong trang này.</p>
          )}

          <div className="connections-trading-actions">
            <button
              ref={startSessionButtonRef}
              className="connections-primary-button"
              type="button"
              onClick={() => void startSession()}
              disabled={!canStartSession}
            >
              <ShieldCheck size={16} aria-hidden="true" />
              {sessionStarting ? "Đang mở phiên…" : isAuthenticated(session) ? "Bắt đầu phiên mới" : "Bắt đầu xác thực Trading"}
            </button>
            <p>
              {statuses.trading?.configured === false
                ? "Lưu API Key và API Secret Trading của bạn ở trên, rồi bắt đầu bước OTP."
                : session?.status === "otp_required"
                  ? verifyState === "unknown"
                    ? "Đang giữ phiên này đến khi hết hạn vì SSI có thể vẫn xử lý yêu cầu trước đó."
                    : "Hoàn tất hoặc đóng bước OTP hiện tại trước khi tạo phiên khác."
                  : "Phiên xác thực và trạng thái luồng dữ liệu realtime được theo dõi riêng."}
            </p>
          </div>

          {isAuthenticated(session) && (
            <Link className="connections-portfolio-link" to="/portfolio">
              Mở Danh mục <ArrowRight size={15} aria-hidden="true" />
            </Link>
          )}
          {statuses.trading?.configured && (
            <button type="button" className="connections-inline-button" disabled={disconnecting || credentialsSaving || sessionStarting || verifyState === "verifying"} onClick={() => void disconnectTrading()}>
              {disconnecting ? "Đang ngắt SSI…" : "Ngắt kết nối SSI"}
            </button>
          )}
          </>}
        </section>
      </div>

      <AccessibleDialog
        open={otpDialogOpen && session?.status === "otp_required"}
        onClose={closeOtpDialog}
        title="Xác thực phiên Trading"
        description="Lấy mã hiện tại theo phương thức xác thực SSI đang dùng cho tài khoản của bạn, rồi nhập hoặc dán mã vào ô bên dưới."
        className="connections-otp-dialog"
        initialFocusRef={otpInputRef}
        returnFocusRef={session?.status === "otp_required" ? resumeOtpRef : startSessionButtonRef}
      >
        {session && session.status === "otp_required" && (
          <form className="connections-otp-form" onSubmit={verifyOtp}>
            <p className="connections-otp-expiry">
              <Clock3 size={16} aria-hidden="true" />
              Phiên hết hạn lúc <strong>{formatDateTime(session.expires_at)}</strong>.
            </p>
            <label className="connections-otp-label" htmlFor="ssi-trading-otp">Mã OTP</label>
            <input
              ref={otpInputRef}
              id="ssi-trading-otp"
              className="connections-otp-input"
              type="text"
              inputMode="numeric"
              pattern="[0-9]{4,8}"
              autoComplete="one-time-code"
              autoCapitalize="off"
              spellCheck={false}
              maxLength={8}
              value={otp}
              disabled={verifyState === "verifying" || verifyState === "unknown"}
              aria-describedby="ssi-trading-otp-help ssi-trading-otp-attempts"
              aria-invalid={verifyState === "error"}
              onChange={(event) => {
                setOtp(event.target.value.replace(/\D/g, "").slice(0, 8));
                if (verifyState === "error") {
                  setVerifyState("idle");
                  setVerifyMessage("");
                }
              }}
            />
            <p id="ssi-trading-otp-help" className="connections-otp-help">
              Nhập từ 4 đến 8 chữ số. Bạn có thể dán mã bằng tính năng dán thông thường của thiết bị.
            </p>

            {verifyState === "verifying" && (
              <p className="connections-otp-state connections-otp-state-info" role="status">
                Đang chờ SSI xác nhận. Có thể đóng cửa sổ này; nếu đóng, trang sẽ không xác nhận một kết quả đến muộn.
              </p>
            )}
            {verifyState === "error" && verifyMessage && (
              <p className="connections-otp-state connections-otp-state-error" role="alert">
                <AlertCircle size={16} aria-hidden="true" /> {verifyMessage}
              </p>
            )}
            {verifyState === "unknown" && verifyMessage && (
              <p className="connections-otp-state connections-otp-state-warning" role="status">{verifyMessage}</p>
            )}

            <p id="ssi-trading-otp-attempts" className="connections-otp-attempts">
              {session.attempts_remaining === null
                ? "Số lượt còn lại chưa được trả về sau lần kiểm tra gần nhất."
                : `Số lượt thử còn lại theo phản hồi máy chủ: ${session.attempts_remaining}.`}
            </p>
            <div className="connections-otp-actions">
              <button type="button" className="connections-secondary-button" onClick={closeOtpDialog}>
                {verifyState === "verifying" || verifyState === "unknown" ? "Đóng" : "Đóng bước OTP"}
              </button>
              <button
                className="connections-primary-button"
                type="submit"
                disabled={otp.length < 4 || otp.length > 8 || verifyState === "verifying" || verifyState === "unknown"}
              >
                {verifyState === "verifying" ? "Đang xác thực…" : verifyState === "unknown" ? "Kết quả chưa rõ" : "Xác nhận OTP"}
              </button>
            </div>
          </form>
        )}
      </AccessibleDialog>
    </main>
  );
}

function ActivityIcon() {
  return <span className="connections-market-mark" aria-hidden="true">FC</span>;
}
