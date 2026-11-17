import { useEffect, useRef, useState, type FormEvent } from "react";
import { KeyRound } from "lucide-react";

import { privateSessionEvent } from "../../api/privateSession";

export type TradingCredentials = { api_key: string; api_secret: string; consumer_id?: string };

export function TradingCredentialsForm({ configured, encryptionConfigured, onSave }: {
  configured: boolean;
  encryptionConfigured: boolean;
  onSave: (credentials: TradingCredentials, signal: AbortSignal) => Promise<void>;
}) {
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [consumerId, setConsumerId] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const controller = useRef<AbortController | null>(null);

  useEffect(() => {
    function clearCredentials() {
      controller.current?.abort();
      setApiKey("");
      setApiSecret("");
      setConsumerId("");
      setSaving(false);
      setError("");
    }
    window.addEventListener(privateSessionEvent, clearCredentials);
    return () => {
      controller.current?.abort();
      window.removeEventListener(privateSessionEvent, clearCredentials);
    };
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving || !apiKey.trim() || !apiSecret.trim()) return;
    const credentials: TradingCredentials = { api_key: apiKey.trim(), api_secret: apiSecret.trim() };
    if (consumerId.trim()) credentials.consumer_id = consumerId.trim();
    const pending = new AbortController();
    controller.current = pending;
    setSaving(true);
    setError("");
    setApiKey("");
    setApiSecret("");
    setConsumerId("");
    try {
      await onSave(credentials, pending.signal);
    } catch (cause) {
      if (!pending.signal.aborted) setError(cause instanceof Error ? cause.message : "Chưa lưu được kết nối SSI.");
    } finally {
      if (!pending.signal.aborted) setSaving(false);
    }
  }

  return <form className="connections-credentials-form" onSubmit={submit} autoComplete="off">
    <h3><KeyRound size={16} aria-hidden="true" />{configured ? "Cập nhật khóa SSI Trading của bạn" : "Kết nối tài khoản SSI của bạn"}</h3>
    <p>Nhập cặp API Key và API Secret SSI Trading. Khóa được mã hóa ở máy chủ và gắn với phiên riêng của trình duyệt này.</p>
    <div className="connections-credentials-fields">
      <label htmlFor="ssi-trading-api-key">API Key<input id="ssi-trading-api-key" type="password" autoComplete="off" spellCheck={false} autoCapitalize="off" value={apiKey} onChange={(event) => setApiKey(event.target.value)} required disabled={saving || !encryptionConfigured} /></label>
      <label htmlFor="ssi-trading-api-secret">API Secret<input id="ssi-trading-api-secret" type="password" autoComplete="off" spellCheck={false} autoCapitalize="off" value={apiSecret} onChange={(event) => setApiSecret(event.target.value)} required disabled={saving || !encryptionConfigured} /></label>
    </div>
    <details className="connections-credentials-extra"><summary>Thông tin bổ sung</summary><label htmlFor="ssi-trading-consumer-id">Client ID / Consumer ID, nếu SSI cung cấp<input id="ssi-trading-consumer-id" type="text" autoComplete="off" spellCheck={false} value={consumerId} onChange={(event) => setConsumerId(event.target.value)} disabled={saving || !encryptionConfigured} /></label></details>
    {!encryptionConfigured && <p className="connections-section-note">Máy chủ cần bật mã hóa thông tin kết nối trước khi nhận khóa SSI.</p>}
    {error && <p className="connections-notice connections-notice-error" role="alert">{error}</p>}
    <button type="submit" className="connections-secondary-button" disabled={saving || !encryptionConfigured || !apiKey.trim() || !apiSecret.trim()}>{saving ? "Đang lưu kết nối…" : "Lưu kết nối Trading"}</button>
    <p className="connections-section-note">Sau khi lưu, bấm “Bắt đầu xác thực Trading” để thực hiện bước OTP.</p>
  </form>;
}
