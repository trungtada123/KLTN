import { useEffect, useRef, useState, type FormEvent } from "react";

import { authSessionEvent } from "../../api/authApi";
import { telegramAccountApi } from "../../api/telegramAccountApi";

const CODE = /^[ABCDEFGHJKLMNPQRSTUVWXYZ2-9]{12}$/;

export function TelegramAccountPanel({ challenge, accountId, username, removeChallenge }: {
  challenge: string | null;
  accountId: string;
  username: string;
  removeChallenge: () => void;
}) {
  const [linked, setLinked] = useState<boolean | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const mutation = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const abort = () => {
      controller.abort();
      mutation.current?.abort();
    };
    window.addEventListener(authSessionEvent, abort);
    void telegramAccountApi.status(controller.signal).then((status) => {
      if (!controller.signal.aborted) setLinked(status.linked);
    }).catch((cause: Error) => {
      if (!controller.signal.aborted) setLoadError(cause.message);
    });
    return () => {
      abort();
      window.removeEventListener(authSessionEvent, abort);
    };
  }, [loadAttempt]);

  async function update(proof?: { challenge: string; code: string }) {
    if (linked === null || mutation.current || Boolean(proof) === linked) return;
    const controller = new AbortController();
    mutation.current = controller;
    setError("");
    setBusy(true);
    try {
      const status = await (proof
        ? telegramAccountApi.link(accountId, proof, controller.signal)
        : telegramAccountApi.unlink(accountId, controller.signal));
      if (controller.signal.aborted) return;
      setLinked(status.linked);
      if (challenge !== null) removeChallenge();
    } catch (cause) {
      if (!controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : "Chưa cập nhật được liên kết Telegram.");
      }
    } finally {
      if (mutation.current === controller) mutation.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const proof = code.trim().toUpperCase();
    if (!challenge || !CODE.test(proof)) return;
    setCode("");
    void update({ challenge, code: proof });
  }

  return <section className="auth-telegram" aria-labelledby="telegram-account-title">
    <h2 id="telegram-account-title">Liên kết Telegram</h2>
    {linked === null && (loadError ? <>
      <p className="auth-error" role="alert">{loadError}</p>
      <button type="button" className="secondary-button" onClick={() => { setLoadError(""); setLoadAttempt(value => value + 1); }}>
        Thử lại
      </button>
    </> : <p className="muted" role="status">Đang kiểm tra liên kết Telegram…</p>)}
    {linked === true && <>
      <p role="status">Đã liên kết Telegram. Gõ <code>/portfolio</code> trong chat riêng để xem tóm tắt Danh mục Cash.</p>
      <button type="button" className="secondary-button" disabled={busy} onClick={() => void update()}>
        {busy ? "Đang hủy liên kết…" : "Hủy liên kết Telegram"}
      </button>
    </>}
    {linked === false && (challenge ? <form className="auth-form" onSubmit={confirm}>
      <p>Bạn đang liên kết với <strong>{username}</strong>. Bot có thể gửi số dư và tóm tắt Danh mục SSI Cash của tài khoản này vào chat riêng. Khóa SSI và OTP chỉ nhập trên Astro Fi.</p>
      <label className="auth-field" htmlFor="telegram-link-code">Mã xác nhận từ bot
        <input id="telegram-link-code" type="text" autoComplete="off" autoCapitalize="characters"
          spellCheck={false} required minLength={12} maxLength={12} value={code}
          onChange={event => setCode(event.target.value.toUpperCase())} disabled={busy} />
      </label>
      <button type="submit" className="primary-button" disabled={busy || !CODE.test(code.trim())}>
        {busy ? "Đang liên kết…" : "Xác nhận liên kết Telegram"}
      </button>
    </form> : <p className="muted">{challenge === ""
      ? "Lời mời không hợp lệ. Mở lời mời mới từ bot Telegram."
      : "Mở chat riêng với bot, gõ /portfolio rồi chọn Liên kết tài khoản Astro Fi."}</p>)}
    {error && <p className="auth-error" role="alert">{error}</p>}
  </section>;
}
