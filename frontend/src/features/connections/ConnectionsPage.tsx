import { FormEvent, useEffect, useState } from "react";
import { Link } from "react-router";

import { apiBase } from "../../api/apiBase";

type Service = "fcdata" | "trading";
type CredentialForm = { consumer_id: string; consumer_secret: string; public_key: string; private_key: string };
type ConnectionStatus = { service: Service; configured: boolean; fingerprint: string | null; encryption_configured: boolean };
type LiveStatus = { live_enabled: boolean; mapping_configured: boolean; mapping_error: string | null; fcdata_configured: boolean; trading_configured: boolean; ready_for_fcdata: boolean; ready_for_trading: boolean };
type Session = { session_id: string; status: string; expires_at: string; attempts_remaining: number };
const empty: CredentialForm = { consumer_id: "", consumer_secret: "", public_key: "", private_key: "" };
async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("Content-Type", "application/json");
  headers.set("X-User-ID", "demo-user");
  const response = await fetch(`${apiBase}${path}`, { ...init, headers });
  if (!response.ok) { const body = await response.json().catch(() => ({})); throw new Error(body.detail ?? `Request failed (${response.status})`); }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export function ConnectionsPage() {
  const [forms, setForms] = useState<Record<Service, CredentialForm>>({ fcdata: { ...empty }, trading: { ...empty } });
  const [statuses, setStatuses] = useState<Partial<Record<Service, ConnectionStatus>>>({});
  const [liveStatus, setLiveStatus] = useState<LiveStatus | null>(null);
  const [message, setMessage] = useState("");
  const [session, setSession] = useState<Session | null>(null);
  const [otp, setOtp] = useState("");

  async function refresh() {
    const results = await Promise.all((["fcdata", "trading"] as Service[]).map((service) => jsonRequest<ConnectionStatus>(`/connections/ssi/credentials/${service}`)));
    setStatuses({ fcdata: results[0], trading: results[1] });
    setLiveStatus(await jsonRequest<LiveStatus>("/connections/ssi/live-status"));
  }
  useEffect(() => { void refresh(); }, []);

  async function save(event: FormEvent, service: Service) {
    event.preventDefault(); setMessage("");
    try { await jsonRequest(`/connections/ssi/credentials/${service}`, { method: "PUT", body: JSON.stringify(forms[service]) }); setForms((current) => ({ ...current, [service]: { ...empty } })); setMessage(`Đã mã hóa và lưu cấu hình ${service === "fcdata" ? "FCData" : "Trading"}.`); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Không thể lưu credential"); }
  }
  async function startSession() {
    setMessage("");
    try { setSession(await jsonRequest<Session>("/connections/ssi/trading/sessions", { method: "POST" })); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Không thể bắt đầu phiên Trading"); }
  }
  async function verifyOtp(event: FormEvent) {
    event.preventDefault(); if (!session) return;
    try { const result = await jsonRequest<Session>(`/connections/ssi/trading/sessions/${session.session_id}/otp`, { method: "POST", body: JSON.stringify({ otp }) }); setSession(result); if (typeof window !== "undefined") sessionStorage.setItem("ssiTradingSessionId", result.session_id); setOtp(""); setMessage("Phiên Trading read-only đã được xác thực."); }
    catch (error) { setMessage(error instanceof Error ? error.message : "OTP không hợp lệ"); }
  }
  function update(service: Service, key: keyof CredentialForm, value: string) { setForms((current) => ({ ...current, [service]: { ...current[service], [key]: value } })); }

  const readiness = liveStatus?.ready_for_fcdata ? "SSI live FCData sẵn sàng" : liveStatus?.live_enabled ? "SSI live chưa sẵn sàng" : "Đang dùng fixture, SSI live đang tắt";
  const fields: (keyof CredentialForm)[] = ["consumer_id", "consumer_secret", "public_key", "private_key"];
  const fieldLabels: Record<keyof CredentialForm, string> = { consumer_id: "ConsumerID", consumer_secret: "ConsumerSecret", public_key: "PublicKey", private_key: "PrivateKey" };
  return <main className="page-shell connections-page"><div className="page-heading"><div><p className="eyebrow">Security boundary</p><h1>Kết nối SSI</h1><p className="muted">FCData dùng credential hệ thống. Chỉ nhập credential Trading riêng cho tài khoản của bạn; secret được gửi thẳng tới backend để mã hóa.</p></div><span className={`status-pill ${liveStatus?.ready_for_fcdata ? "" : "warning"}`}><span className="status-dot" />{readiness}</span></div>{liveStatus?.mapping_error && <p className="notice warning" role="alert">Mapping SSI không hợp lệ: {liveStatus.mapping_error}</p>}<div className="connection-grid">{(["trading"] as Service[]).map((service) => <form className="panel credential-form" onSubmit={(event) => save(event, service)} key={service}><div className="panel-heading"><div><p className="eyebrow">Portfolio read-only</p><h2>SSI Trading</h2></div><span className={statuses[service]?.configured ? "connected" : "muted"}>{statuses[service]?.configured ? "Đã cấu hình" : "Chưa cấu hình"}</span></div>{fields.map((key) => <label key={key}>{fieldLabels[key]}<input type="password" autoComplete="off" value={forms[service][key]} onChange={(event) => update(service, key, event.target.value)} required /></label>)}<button type="submit">Mã hóa và lưu</button>{statuses[service]?.fingerprint && <small className="muted">Fingerprint: {statuses[service]?.fingerprint}</small>}<button className="secondary-button" type="button" disabled={!statuses.trading?.configured} onClick={startSession}>Bắt đầu phiên OTP</button></form>)}</div>{message && <p className="notice" role="status">{message}</p>}{session?.status === "authenticated" && <p className="notice"><strong>Phiên Trading đã xác thực.</strong> <Link className="ticker-link" to="/portfolio">Mở Portfolio →</Link></p>}{session && session.status === "otp_required" && <div className="modal-backdrop"><form className="otp-modal" onSubmit={verifyOtp}><p className="eyebrow">SSI Trading</p><h2>Xác thực OTP</h2><p className="muted">OTP chỉ tồn tại trong request xác thực này. Phiên hết hạn lúc {new Date(session.expires_at).toLocaleTimeString("vi-VN")}.</p><label>Mã OTP<input inputMode="numeric" pattern="[0-9]{4,8}" autoComplete="one-time-code" value={otp} onChange={(event) => setOtp(event.target.value)} autoFocus required /></label><div className="modal-actions"><button type="button" className="secondary-button" onClick={() => { setSession(null); setOtp(""); }}>Hủy</button><button type="submit">Xác thực</button></div><small className="muted">Còn {session.attempts_remaining} lần thử</small></form></div>}</main>;
}
