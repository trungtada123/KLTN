import { useState, type FormEvent, type ReactNode } from "react";
import { ArrowLeft, ArrowRight, KeyRound, UserRound } from "lucide-react";
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from "react-router";

import { useAuth } from "./AuthSession";
import { safeAuthNext } from "./authNavigation";
import { TelegramAccountPanel } from "./TelegramAccountPanel";

function AuthCard({ title, description, icon, children }: {
  title: string; description: string; icon: ReactNode; children: ReactNode;
}) {
  return <main className="page-shell auth-main">
    <section className="panel auth-card">
      <Link className="auth-back" to="/chat"><ArrowLeft size={15} />Tiếp tục hỏi đáp</Link>
      <span className="auth-icon" aria-hidden="true">{icon}</span>
      <h1>{title}</h1>
      <p className="auth-description">{description}</p>
      {children}
    </section>
  </main>;
}

function UsernameField({ value, onChange, create = false }: {
  value: string; onChange: (value: string) => void; create?: boolean;
}) {
  return <div className="auth-field"><label htmlFor="auth-username">Tên đăng nhập</label>
    <input id="auth-username" name="username" type="text" autoComplete="username" required minLength={3} maxLength={40}
      pattern={"[A-Za-z0-9_.\\-]{3,40}"} autoCapitalize="none" spellCheck={false}
      value={value} onChange={event => onChange(event.target.value)} onBlur={() => onChange(value.trim())}
      aria-describedby={create ? "auth-username-help" : undefined} />
    {create && <small id="auth-username-help">3–40 ký tự: chữ cái, chữ số, dấu chấm, gạch dưới hoặc gạch ngang.</small>}
  </div>;
}

function PasswordField({ label = "Mật khẩu", name = "password", value, onChange, create = false }: {
  label?: string; name?: string; value: string; onChange: (value: string) => void; create?: boolean;
}) {
  return <div className="auth-field"><label htmlFor={`auth-${name}`}>{label}</label>
    <input id={`auth-${name}`} name={name} type="password" autoComplete={create ? "new-password" : "current-password"}
      required minLength={create ? 12 : 1} maxLength={128} value={value}
      onChange={event => onChange(event.target.value)} aria-describedby={create && name === "password" ? "auth-password-help" : undefined} />
    {create && name === "password" && <small id="auth-password-help">Từ 12 đến 128 ký tự.</small>}
  </div>;
}

function Feedback({ error, notice = "" }: { error: string; notice?: string }) {
  return <>
    {error && <p className="auth-error" role="alert">{error}</p>}
    {notice && <p className="auth-notice" role="status">{notice}</p>}
  </>;
}

export function LoginPage() {
  const auth = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const search = new URLSearchParams(location.search);
  const next = safeAuthNext(search.get("next"));
  const [username, setUsername] = useState(() => search.get("username")?.slice(0, 40) ?? "");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const notice = typeof location.state?.notice === "string" ? location.state.notice as string : "";

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setError("");
    const submittedPassword = password;
    setPassword("");
    try {
      await auth.login(username.trim(), submittedPassword);
      navigate(next, { replace: true });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Chưa đăng nhập được. Vui lòng thử lại.");
    } finally { setBusy(false); }
  }

  if (auth.user) return <Navigate to={next} replace />;
  return <AuthCard title="Đăng nhập Astro Fi" icon={<UserRound size={24} />}
    description="Mở lịch sử hỏi đáp trên các thiết bị và kết nối danh mục SSI của bạn.">
    <form onSubmit={submit} className="auth-form">
      <UsernameField value={username} onChange={setUsername} />
      <PasswordField value={password} onChange={setPassword} />
      <Feedback error={error} notice={notice} />
      <button type="submit" disabled={busy || auth.enabled === false}>{busy ? "Đang đăng nhập…" : "Đăng nhập"}<ArrowRight size={17} /></button>
    </form>
    {auth.enabled === false && <p className="auth-notice" role="status">Chức năng tài khoản chưa được bật trên bản này.</p>}
    <p className="auth-footer">Chưa có tài khoản? <Link to={`/register?${new URLSearchParams({ next })}`}>Đăng ký</Link></p>
  </AuthCard>;
}

export function RegisterPage() {
  const auth = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const next = safeAuthNext(new URLSearchParams(location.search).get("next"));
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setError("");
    if (password !== confirmation) { setError("Hai mật khẩu chưa trùng nhau."); return; }
    setBusy(true);
    const submittedPassword = password;
    const submittedConfirmation = confirmation;
    setPassword(""); setConfirmation("");
    try {
      await auth.register(username.trim(), submittedPassword, submittedConfirmation);
      navigate(next, { replace: true });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Chưa đăng ký được tài khoản.");
    } finally { setBusy(false); }
  }

  if (auth.user) return <Navigate to={next} replace />;
  return <AuthCard title="Tạo tài khoản Astro Fi" icon={<UserRound size={24} />}
    description="Lưu lịch sử theo tài khoản và mở lại khi đăng nhập trên thiết bị khác.">
    <form onSubmit={submit} className="auth-form">
      <UsernameField value={username} onChange={setUsername} create />
      <PasswordField value={password} onChange={setPassword} create />
      <PasswordField label="Nhập lại mật khẩu" name="password_confirmation" value={confirmation} onChange={setConfirmation} create />
      <Feedback error={error} />
      <button type="submit" disabled={busy || auth.enabled === false}>{busy ? "Đang tạo tài khoản…" : "Đăng ký"}<ArrowRight size={17} /></button>
    </form>
    <p className="auth-footer">Đã có tài khoản? <Link to={`/login?${new URLSearchParams({ next })}`}>Đăng nhập</Link></p>
  </AuthCard>;
}

export function AccountPage() {
  const auth = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [currentPassword, setCurrentPassword] = useState("");
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const username = auth.user?.username ?? "";
  const requestedChallenge = searchParams.get("telegram_link");
  const challenge = requestedChallenge === null || /^[A-Za-z0-9_-]{22}$/.test(requestedChallenge)
    ? requestedChallenge : "";

  function removeTelegramChallenge() {
    const next = new URLSearchParams(searchParams);
    next.delete("telegram_link");
    setSearchParams(next, { replace: true });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setError("");
    if (password !== confirmation) { setError("Hai mật khẩu mới chưa trùng nhau."); return; }
    setBusy(true);
    const submittedCurrent = currentPassword;
    const submittedPassword = password;
    const submittedConfirmation = confirmation;
    setCurrentPassword(""); setPassword(""); setConfirmation("");
    try {
      const notice = await auth.changePassword(submittedCurrent, submittedPassword, submittedConfirmation);
      navigate(`/login?${new URLSearchParams({ username })}`, { replace: true, state: { notice } });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Chưa đổi được mật khẩu.");
    } finally { setBusy(false); }
  }

  return <AuthCard title="Tài khoản Astro Fi" icon={<KeyRound size={24} />}
    description={auth.user ? `Tên đăng nhập: ${username}.` : "Chức năng tài khoản chưa được bật trên bản này."}>
    {auth.user && <>
      <TelegramAccountPanel key={`${auth.user.id}:${challenge ?? "none"}`} challenge={challenge} username={username}
        accountId={auth.user.id} removeChallenge={removeTelegramChallenge} />
      <h2 className="auth-section-title">Đổi mật khẩu</h2>
      <p className="auth-description">Sau khi đổi mật khẩu, bạn cần đăng nhập lại trên các thiết bị.</p>
      <form className="auth-form" onSubmit={submit}>
        <input type="text" name="username" autoComplete="username" value={username} readOnly hidden />
        <PasswordField label="Mật khẩu hiện tại" name="current_password" value={currentPassword} onChange={setCurrentPassword} />
        <PasswordField label="Mật khẩu mới" value={password} onChange={setPassword} create />
        <PasswordField label="Nhập lại mật khẩu mới" name="password_confirmation" value={confirmation} onChange={setConfirmation} create />
        <Feedback error={error} />
        <button type="submit" disabled={busy}>{busy ? "Đang đổi mật khẩu…" : "Đổi mật khẩu"}<ArrowRight size={17} /></button>
      </form>
    </>}
  </AuthCard>;
}
