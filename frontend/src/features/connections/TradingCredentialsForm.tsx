import { useEffect, useRef, useState, type FormEvent } from "react";
import { CheckCircle2, KeyRound, LockKeyhole } from "lucide-react";

import { privateSessionEvent } from "../../api/privateSession";

export type TradingCredentials = { api_key: string; api_secret: string };

export function TradingCredentialsForm({ configured, encryptionConfigured, onSave, accountMode = false }: {
  configured: boolean;
  encryptionConfigured: boolean;
  accountMode?: boolean;
  onSave: (credentials: TradingCredentials, signal: AbortSignal) => Promise<void>;
}) {
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState(false);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => {
    function clearCredentials() {
      controller.current?.abort();
      setApiKey("");
      setApiSecret("");
      setSaving(false);
      setError("");
      setEditing(false);
    }
    window.addEventListener(privateSessionEvent, clearCredentials);
    return () => {
      controller.current?.abort();
      window.removeEventListener(privateSessionEvent, clearCredentials);
    };
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving || !encryptionConfigured || !apiKey.trim() || !apiSecret.trim()) return;
    const credentials: TradingCredentials = { api_key: apiKey.trim(), api_secret: apiSecret.trim() };
    const pending = new AbortController();
    controller.current = pending;
    setSaving(true);
    setError("");
    setApiKey("");
    setApiSecret("");
    try {
      await onSave(credentials, pending.signal);
      if (!pending.signal.aborted) setEditing(false);
    } catch (cause) {
      if (!pending.signal.aborted) setError(cause instanceof Error ? cause.message : "Chưa lưu được kết nối SSI.");
    } finally {
      if (!pending.signal.aborted) setSaving(false);
    }
  }

  if (configured && !editing) return (
    <div className="connections-credentials-form connections-credentials-saved">
      <span className="connections-credential-icon"><CheckCircle2 size={21} aria-hidden="true" /></span>
      <div>
        <h3>Đã lưu kết nối SSI của bạn</h3>
        <p>Dùng lại cặp khóa đã lưu để xác thực OTP.</p>
      </div>
      <button type="button" className="connections-secondary-button" onClick={() => setEditing(true)}>Đổi khóa SSI</button>
    </div>
  );

  return (
    <form className="connections-credentials-form" onSubmit={submit} autoComplete="off" aria-busy={saving}>
      <div className="connections-credential-heading">
        <span className="connections-credential-icon"><KeyRound size={21} aria-hidden="true" /></span>
        <div>
          <h3>{configured ? "Cập nhật khóa SSI Trading" : "Lưu khóa SSI Trading"}</h3>
          <p>Nhập cặp khóa do SSI cấp cho tài khoản Trading của bạn.</p>
        </div>
      </div>
      <fieldset className="connections-credentials-fields" disabled={saving || !encryptionConfigured}>
        <label htmlFor="ssi-trading-api-key">
          API Key
          <input id="ssi-trading-api-key" type="password" autoComplete="off" spellCheck={false} autoCapitalize="off" value={apiKey} onChange={(event) => setApiKey(event.target.value)} required />
        </label>
        <label htmlFor="ssi-trading-api-secret">
          API Secret
          <input id="ssi-trading-api-secret" type="password" autoComplete="off" spellCheck={false} autoCapitalize="off" value={apiSecret} onChange={(event) => setApiSecret(event.target.value)} required />
        </label>
      </fieldset>
      {!encryptionConfigured && <p className="connections-section-note" role="status">Máy chủ cần bật mã hóa thông tin kết nối trước khi nhận khóa SSI.</p>}
      {error && <p className="connections-notice connections-notice-error" role="alert">{error}</p>}
      <div className="connections-credential-footer">
        <p><LockKeyhole size={15} aria-hidden="true" />{accountMode ? "Khóa được mã hóa và lưu theo tài khoản Astro Fi của bạn." : "Khóa được mã hóa và gắn với phiên riêng của trình duyệt này."}</p>
        <div className="connections-credential-buttons">
          {editing && <button type="button" className="connections-secondary-button" disabled={saving} onClick={() => {
            setApiKey("");
            setApiSecret("");
            setError("");
            setEditing(false);
          }}>Huỷ</button>}
          <button type="submit" className="connections-primary-button" disabled={saving || !encryptionConfigured || !apiKey.trim() || !apiSecret.trim()}>{saving ? "Đang lưu kết nối…" : "Lưu kết nối Trading"}</button>
        </div>
      </div>
    </form>
  );
}
