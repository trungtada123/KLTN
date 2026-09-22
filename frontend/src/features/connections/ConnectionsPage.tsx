import { FormEvent, useEffect, useState } from "react";
import { Link } from "react-router";
import {
  ShieldCheck,
  Lock,
  AlertCircle,
  CheckCircle2,
  Fingerprint,
  ArrowRight,
  ShieldAlert,
  MessageSquare,
  ClipboardPaste
} from "lucide-react";

import { apiBase } from "../../api/apiBase";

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
  ready_for_fcdata: boolean;
  ready_for_trading: boolean;
};
type Session = {
  session_id: string;
  status: string;
  expires_at: string;
  attempts_remaining: number;
};

type VerifyState = "idle" | "verifying" | "success" | "error";

async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("Content-Type", "application/json");
  headers.set("X-User-ID", "demo-user");
  const response = await fetch(`${apiBase}${path}`, { ...init, headers });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail ?? `Request failed (${response.status})`);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export function ConnectionsPage() {
  const [statuses, setStatuses] = useState<Partial<Record<Service, ConnectionStatus>>>({});
  const [liveStatus, setLiveStatus] = useState<LiveStatus | null>(null);
  const [message, setMessage] = useState("");
  const [session, setSession] = useState<Session | null>(null);
  const [otp, setOtp] = useState("");
  const [verifyState, setVerifyState] = useState<VerifyState>("idle");
  // The orbit is a visual echo of the user's OTP, never decorative data.
  const orbitDigits = otp.slice(0, 6).split("");

  async function refresh() {
    const results = await Promise.all(
      (["fcdata", "trading"] as Service[]).map((service) =>
        jsonRequest<ConnectionStatus>(`/connections/ssi/credentials/${service}`),
      ),
    );
    setStatuses({ fcdata: results[0], trading: results[1] });
    setLiveStatus(await jsonRequest<LiveStatus>("/connections/ssi/live-status"));
  }

  useEffect(() => {
    void refresh();
  }, []);

  async function startSession() {
    setMessage("");
    setVerifyState("idle");
    setOtp("");
    try {
      setSession(await jsonRequest<Session>("/connections/ssi/trading/sessions", { method: "POST" }));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Không thể bắt đầu phiên Trading");
    }
  }

  async function verifyOtp(event: FormEvent) {
    event.preventDefault();
    if (!session || verifyState === "verifying" || verifyState === "success") return;
    setVerifyState("verifying");
    setMessage("");
    try {
      const result = await jsonRequest<Session>(
        `/connections/ssi/trading/sessions/${session.session_id}/otp`,
        { method: "POST", body: JSON.stringify({ otp }) },
      );
      setVerifyState("success");
      window.setTimeout(() => {
        setSession(result);
        if (typeof window !== "undefined") {
          sessionStorage.setItem("ssiTradingSessionId", result.session_id);
        }
        setOtp("");
        setMessage("Phiên SSI Trading Read-only đã được xác thực thành công.");
        setVerifyState("idle");
      }, 850);
    } catch (error) {
      setVerifyState("error");
      setMessage(error instanceof Error ? error.message : "OTP không hợp lệ hoặc đã hết hạn");
    }
  }

  const readiness = liveStatus?.ready_for_fcdata
    ? "SSI live FCData sẵn sàng"
    : liveStatus?.live_enabled
    ? "SSI live chưa sẵn sàng"
    : "Đang dùng fixture, SSI live đang tắt";

  return (
    <main className="page-shell connections-page">
      <div className="page-heading">
        <div>
          <h1>Kết nối SSI Gateway</h1>
          <p className="muted">
            FCData sử dụng credential hệ thống. Credential SSI Trading được bảo vệ bởi lớp mã hóa Envelope RSA 2048-bit trên server.
          </p>
        </div>
        <span className={`status-pill ${liveStatus?.ready_for_fcdata ? "" : "warning"}`}>
          <span className="status-dot" />
          {readiness}
        </span>
      </div>

      {liveStatus?.mapping_error && (
        <div className="error-banner" role="alert">
          <ShieldAlert size={18} />
          <span>Mapping SSI không hợp lệ: {liveStatus.mapping_error}</span>
        </div>
      )}

      <div className="connection-grid">
        {(["trading"] as Service[]).map((service) => (
          <form
            className="panel credential-form"
            key={service}
          >
            <div className="panel-heading">
              <div>
                <h2>SSI Trading API</h2>
              </div>
              <span className={statuses[service]?.configured ? "connected" : "muted"}>
                {statuses[service]?.configured ? (
                  <>
                    <CheckCircle2 size={15} /> Đã cấu hình
                  </>
                ) : (
                  "Chưa cấu hình"
                )}
              </span>
            </div>

            <p className="notice">Đang dùng cặp API của chủ hệ thống để kiểm thử luồng SSI. Không có ô nhập khóa ở chế độ này; token và private key chỉ được giữ phía server.</p>

            {statuses[service]?.fingerprint && (
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                  fontSize: "0.78rem",
                  color: "var(--muted)",
                  fontFamily: "var(--font-mono)",
                }}
              >
                <Fingerprint size={14} />
                <span>Fingerprint: {statuses[service]?.fingerprint}</span>
              </div>
            )}

            <button
              className="secondary-button"
              type="button"
              disabled={!statuses.trading?.configured}
              onClick={startSession}
            >
              <span>Bắt đầu phiên xác thực OTP</span>
              <ArrowRight size={14} />
            </button>
          </form>
        ))}

        {/* Thẻ hướng dẫn bảo mật */}
        <div className="panel" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div className="panel-heading">
            <h2>
              <ShieldCheck size={18} color="var(--brand)" /> Tiêu chuẩn An toàn Dữ liệu
            </h2>
          </div>
          <p className="muted">
            Hệ thống tuân thủ nguyên tắc Least Privilege (Quyền hạn tối thiểu):
          </p>
          <ul style={{ paddingLeft: 20, margin: 0, color: "var(--ink-secondary)", fontSize: "0.88rem", lineHeight: 1.7 }}>
            <li><strong>Chỉ đọc (Read-only):</strong> Astro Fi chỉ truy vấn số dư và vị thế danh mục; tuyệt đối không đặt lệnh mua/bán tiền thật.</li>
            <li><strong>Không lưu OTP:</strong> Mã xác thực OTP chỉ gửi 1 lần qua HTTPS để lấy session token có thời hạn ngắn.</li>
            <li><strong>Mã hóa cục bộ:</strong> Private Key được bảo vệ bởi server vault độc lập.</li>
          </ul>

          {session?.status === "authenticated" && (
            <div className="notice" style={{ marginTop: "auto" }}>
              <CheckCircle2 size={16} />
              <div>
                <strong>Phiên Trading đang hoạt động.</strong>{" "}
                <Link className="ticker-link" to="/portfolio" style={{ marginLeft: 6 }}>
                  Vào xem Portfolio →
                </Link>
              </div>
            </div>
          )}
        </div>
      </div>

      {message && (
        <div className="notice" role="status" style={{ marginTop: 24 }}>
          <CheckCircle2 size={16} />
          <span>{message}</span>
        </div>
      )}

      {/* MODAL OTP HIỆN ĐẠI */}
      {session && session.status === "otp_required" && (
        <div className="modal-backdrop" role="presentation">
          <form className={`otp-modal otp-modal-${verifyState}`} onSubmit={verifyOtp} role="dialog" aria-modal="true" aria-labelledby="otp-dialog-title">
            <div className="otp-visual" aria-hidden="true">
              <span className="otp-visual-icon">
                {verifyState === "success" ? <CheckCircle2 size={30} /> : <ShieldCheck size={30} />}
              </span>
            </div>
            <div className="otp-modal-header">
              <div className="otp-security-mark" aria-hidden="true">
                {verifyState === "success" ? <CheckCircle2 size={24} /> : <Fingerprint size={24} />}
              </div>
              <div>
                <p className="modal-context"><Lock size={12} /> Xác thực bảo mật</p>
                <h2 id="otp-dialog-title">Nhập mã OTP SSI</h2>
              </div>
            </div>
            <p className="muted">
              Nhập mã 6 chữ số từ SSI Smart OTP. Phiên hết hạn lúc{" "}
              <strong>{new Date(session.expires_at).toLocaleTimeString("vi-VN")}</strong>.
            </p>

            <div className="otp-message-card">
              <div className="otp-message-icon"><MessageSquare size={17} /></div>
              <div className="otp-message-copy">
                <strong>Tin nhắn OTP</strong>
                <span>Mã xác thực SSI đã được gửi đến bạn</span>
              </div>
              <button
                className="otp-fill-button"
                type="button"
                onClick={async () => {
                  try {
                    const clipboardValue = await navigator.clipboard.readText();
                    const clipboardOtp = clipboardValue.replace(/\D/g, "").slice(0, 6);
                    if (clipboardOtp) {
                      setOtp(clipboardOtp);
                      setVerifyState("idle");
                    }
                  } catch {
                    setMessage("Không thể đọc clipboard. Bạn nhập mã OTP thủ công nhé.");
                  }
                }}
              >
                <ClipboardPaste size={14} /> Điền mã
              </button>
            </div>

            <label className="otp-field-label">
              <span>Mã xác thực OTP</span>
              <span className="otp-field-hint">{otp.length}/6 chữ số</span>
              <div className="otp-code-field">
                <div className="otp-slots" aria-hidden="true">
                  {Array.from({ length: 6 }, (_, index) => (
                    <span className={`otp-slot ${index < otp.length ? "filled" : ""} ${index === otp.length && verifyState === "idle" ? "active" : ""}`} key={index}>
                      {otp[index] ?? ""}
                    </span>
                  ))}
                </div>
                <span className={`otp-number-orbit ${otp.length === 6 ? "otp-number-orbit-ready" : ""}`} aria-hidden="true">
                  {otp.length === 6 && orbitDigits.map((digit, index) => (
                    <span className={`otp-orbit-digit otp-orbit-digit-${index + 1}`} key={`${digit}-${index}`}>
                      {digit}
                    </span>
                  ))}
                </span>
              <input
                inputMode="numeric"
                pattern="[0-9]{6}"
                autoComplete="one-time-code"
                value={otp}
                onChange={(event) => {
                  setOtp(event.target.value.replace(/\D/g, "").slice(0, 6));
                  if (verifyState === "error") setVerifyState("idle");
                }}
                aria-label="Mã xác thực OTP gồm 6 chữ số"
                maxLength={6}
                autoFocus
                required
              />
              </div>
            </label>

            {verifyState === "verifying" && <div className="otp-state-text"><span className="otp-spinner" /> Đang kiểm tra với SSI…</div>}
            {verifyState === "success" && <div className="otp-state-text otp-state-success"><CheckCircle2 size={16} /> Đã xác thực. Đang mở phiên an toàn…</div>}
            {verifyState === "error" && <div className="otp-state-text otp-state-error"><AlertCircle size={16} /> Mã chưa đúng hoặc đã hết hạn. Bạn thử lại nhé.</div>}

            <div className="modal-actions">
              <button
                type="button"
                className="secondary-button"
                disabled={verifyState === "verifying" || verifyState === "success"}
                onClick={() => {
                  setSession(null);
                  setOtp("");
                  setVerifyState("idle");
                }}
              >
                Hủy bỏ
              </button>
              <button type="submit" disabled={otp.length !== 6 || verifyState === "verifying" || verifyState === "success"}>
                {verifyState === "verifying" ? "Đang xác thực" : verifyState === "success" ? "Đã xác thực" : "Xác nhận OTP"}
                {verifyState !== "verifying" && verifyState !== "success" && <ArrowRight size={14} />}
              </button>
            </div>

            <small className="muted" style={{ textAlign: "center", display: "block" }}>
              Còn lại <strong>{session.attempts_remaining}</strong> lần thử
            </small>
          </form>
        </div>
      )}
    </main>
  );
}
