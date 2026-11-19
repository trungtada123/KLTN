import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { MessageSquare, TrendingUp, PieChart, ShieldCheck, FlaskConical, Newspaper, Sun, Moon, PanelLeftClose, PanelLeftOpen, Search, MoreHorizontal, ArrowUpRight, Sparkles, LogIn, LogOut, UserRound } from "lucide-react";
import { Link, NavLink, useLocation, useNavigate } from "react-router";
import { AstroFiLogo } from "./AstroFiLogo";
import { AccessibleDialog } from "./AccessibleDialog";
import { marketApi } from "../api/marketApi";
import { apiBase } from "../api/apiBase";
import { useAuth } from "../features/auth/AuthSession";
import { loginPath } from "../features/auth/authNavigation";

const researchLinks = [
  { to: "/chat", label: "Hỏi đáp", icon: MessageSquare },
  { to: "/market", label: "Thị trường", icon: TrendingUp },
  { to: "/news", label: "Thư viện tin", icon: Newspaper },
  { to: "/portfolio", label: "Danh mục", icon: PieChart },
];
const toolLinks = [
  { to: "/connections", label: "Kết nối SSI", icon: ShieldCheck },
  { to: "/backtest", label: "Kiểm thử chiến lược", icon: FlaskConical },
];
function preference(key: string) { try { return localStorage.getItem(key); } catch { return null; } }
function savePreference(key: string, value: string) { try { localStorage.setItem(key, value); } catch { /* Optional browser preference. */ } }
function decodePathSegment(value: string) { try { return decodeURIComponent(value); } catch { return value; } }
type LiveStatus = { ready_for_fcdata: boolean; fcdata_configured: boolean };
async function readLiveStatus({ signal }: { signal: AbortSignal }): Promise<LiveStatus> {
  const response = await fetch(`${apiBase}/connections/ssi/live-status`, { credentials: "include", signal: AbortSignal.any([signal, AbortSignal.timeout(20_000)]) });
  if (!response.ok) throw new Error("Chưa kiểm tra được cấu hình SSI");
  return response.json() as Promise<LiveStatus>;
}

export function AppShell({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  const auth = useAuth();
  const [signingOut, setSigningOut] = useState(false);
  const [logoutError, setLogoutError] = useState("");
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = preference("astrofi_theme");
    return saved === "light" || saved === "dark" ? saved : window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  });
  const [collapsed, setCollapsed] = useState(() => preference("astrofi_sidebar") === "collapsed");
  const [reducedMotion, setReducedMotion] = useState(() => preference("astrofi_motion") === "reduced");
  const [moreOpen, setMoreOpen] = useState(false);
  const [tickerSearch, setTickerSearch] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchError, setSearchError] = useState("");
  useEffect(() => { const timer = window.setTimeout(() => setSearchQuery(tickerSearch.trim()), 250); return () => window.clearTimeout(timer); }, [tickerSearch]);
  const securities = useQuery({ queryKey: ["market-shell-search",searchQuery], queryFn: () => marketApi.fullInstruments({search:searchQuery,limit:12}), staleTime: 30_000, enabled: searchQuery.length > 0 });
  const status = useQuery({ queryKey: ["ssi-shell-status"], queryFn: readLiveStatus, staleTime: 30_000, retry: false });
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    savePreference("astrofi_theme", theme);
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#F6F7F9" : "#0B111A");
  }, [theme]);
  useEffect(() => savePreference("astrofi_sidebar", collapsed ? "collapsed" : "expanded"), [collapsed]);
  useEffect(() => {
    document.documentElement.dataset.reducedMotion = String(reducedMotion);
    savePreference("astrofi_motion", reducedMotion ? "reduced" : "system");
  }, [reducedMotion]);
  useEffect(() => { setMoreOpen(false); setSearchError(""); }, [location.pathname]);
  const toggleTheme = () => setTheme(value => value === "light" ? "dark" : "light");
  const themeLabel = `Chuyển sang giao diện ${theme === "light" ? "tối" : "sáng"}`;
  const motionLabel = reducedMotion ? "Giảm chuyển động" : "Chuyển động theo thiết bị";
  const toggleMotion = () => setReducedMotion(value => !value);
  const pageTitle = [...researchLinks, ...toolLinks].find(item => location.pathname === item.to)?.label
    ?? (location.pathname.startsWith("/asset/") ? `Cổ phiếu ${decodePathSegment(location.pathname.split("/").at(-1) ?? "")}` : location.pathname.startsWith("/evidence/") ? "Bằng chứng phân tích" : ["/login", "/register", "/account"].includes(location.pathname) ? "Tài khoản" : "Hỏi đáp");
  useEffect(() => { document.title = `${pageTitle} · Astro Fi`; }, [pageTitle]);
  const suggestions = (securities.data?.items ?? []).filter(item => !tickerSearch.trim() || `${item.ticker} ${item.company_name ?? ""}`.toLocaleLowerCase("vi").includes(tickerSearch.trim().toLocaleLowerCase("vi"))).slice(0, 12);
  function openTicker(event: FormEvent) {
    event.preventDefault();
    const ticker = tickerSearch.trim().toUpperCase();
    if (!/^[A-Z0-9_ .-]{1,16}$/.test(ticker)) { setSearchError("Nhập mã do SSI trả về, ví dụ FPT."); return; }
    setSearchError(""); setTickerSearch(""); navigate(`/asset/${encodeURIComponent(ticker)}`);
  }
  async function signOut() {
    if (signingOut) return;
    setSigningOut(true); setLogoutError("");
    try {
      await auth.logout();
      navigate("/chat", { replace: true });
    } catch (cause) {
      setLogoutError(cause instanceof Error ? cause.message : "Chưa đăng xuất được. Vui lòng thử lại.");
    } finally { setSigningOut(false); }
  }
  function navLinks(items: typeof researchLinks, className = "rail-nav") {
    const activeIndex = items.findIndex(item => item.to === location.pathname || (item.to === "/chat" && location.pathname === "/"));
    return <nav className={className} aria-label={className === "more-navigation" ? "Điều hướng bổ sung" : items === researchLinks ? "Nghiên cứu" : "Công cụ"}>
      {className === "rail-nav" && activeIndex >= 0 && <span className="rail-nav-indicator" aria-hidden="true" style={{ transform: `translateY(${activeIndex * 50}px)` }} />}
      {items.map(({ to, label, icon: Icon }) => <NavLink key={to} to={to} aria-label={label} title={label} onClick={() => setMoreOpen(false)} className={({ isActive }) => isActive || (to === "/chat" && location.pathname === "/") ? "active" : undefined}><Icon size={19} aria-hidden="true" /><span>{label}</span></NavLink>)}
    </nav>;
  }
  return (
    <div className={`app-frame concept-shell${collapsed ? " rail-collapsed" : ""}`}>
      <a className="skip-link" href="#research-content">Đi tới nội dung</a>
      <aside className="side-rail">
        <div className="rail-brand-block"><Link className="brand" to="/chat" aria-label="Astro Fi — Hỏi đáp"><span className="brand-logo-badge"><AstroFiLogo size={32} /></span><span className="brand-text-wrap"><span className="brand-title">Astro Fi</span><span className="brand-sub">Sổ nghiên cứu tài chính</span></span></Link></div>
        <p className="rail-section-label">Nghiên cứu</p>
        {navLinks(researchLinks)}
        <p className="rail-section-label rail-section-secondary">Công cụ</p>
        {navLinks(toolLinks)}
        <div className="rail-bottom">
          <button type="button" className="theme-toggle-btn" onClick={toggleTheme} aria-label={themeLabel} title={themeLabel}>{theme === "light" ? <Moon size={19} /> : <Sun size={19} />}<span>Giao diện {theme === "light" ? "sáng" : "tối"}</span></button>
          <button type="button" className="motion-toggle-btn" onClick={toggleMotion} aria-label={motionLabel} aria-pressed={reducedMotion} title={`${motionLabel} — bấm để đổi`}><Sparkles size={19} /><span>{reducedMotion ? "Giảm hiệu ứng" : "Hiệu ứng giao diện"}</span></button>
          <button type="button" className="rail-collapse-button" onClick={() => setCollapsed(value => !value)} aria-label={collapsed ? "Mở rộng điều hướng" : "Thu gọn điều hướng"} aria-expanded={!collapsed} title={collapsed ? "Mở rộng điều hướng" : "Thu gọn điều hướng"}>{collapsed ? <PanelLeftOpen size={19} /> : <PanelLeftClose size={19} />}<span>Thu gọn điều hướng</span></button>
          <p className="rail-source-mark">Phân tích có nguồn dẫn.<br />Quyết định trong tay bạn.</p>
        </div>
      </aside>
      <div className="app-content">
        <header className="topbar">
          <Link className="mobile-brand brand" to="/chat" aria-label="Astro Fi — Hỏi đáp"><AstroFiLogo size={28} /></Link>
          <div className="topbar-context"><span className="topbar-product">Astro Fi</span><span aria-hidden="true" className="topbar-divider" /><span className="topbar-page-title">{pageTitle}</span></div>
          <form className="ticker-search" role="search" onSubmit={openTicker}>
            <Search size={16} aria-hidden="true" />
            <label className="sr-only" htmlFor="shell-ticker-search">Tìm mã cổ phiếu</label>
            <input id="shell-ticker-search" placeholder="Tìm mã cổ phiếu…" value={tickerSearch} onChange={event => { setTickerSearch(event.target.value); setSearchError(""); }} list="ssi-ticker-options" autoComplete="off" maxLength={60} aria-describedby={searchError ? "ticker-search-error" : undefined} aria-invalid={!!searchError} />
            <datalist id="ssi-ticker-options">{suggestions.map(item => <option key={item.ticker} value={item.ticker}>{item.company_name ?? item.ticker} · {item.exchange || "HOSE"}</option>)}</datalist>
            <button type="submit" aria-label="Mở cổ phiếu"><ArrowUpRight size={17} /></button>
            {searchError && <span id="ticker-search-error" role="alert" className="ticker-search-error">{searchError}</span>}
          </form>
          <Link to="/connections" className={`shell-ssi-status${status.data?.ready_for_fcdata ? " ready" : ""}`} title="Trạng thái cấu hình dữ liệu SSI; không biểu thị kết nối stream."><span aria-hidden="true" />SSI · {status.isPending ? "Đang kiểm tra" : status.isError ? "Chưa kiểm tra" : status.data?.ready_for_fcdata ? "Đã cấu hình" : status.data?.fcdata_configured ? "Chưa sẵn sàng" : "Chưa cấu hình"}</Link>
          {auth.enabled !== false && <div className="shell-account-actions">
            {auth.user ? <>
              <Link className="shell-account-profile" to="/account" title="Tài khoản và mật khẩu" aria-label={`Tài khoản ${auth.user.username}`}><UserRound size={16} /><span className="shell-account-name">{auth.user.display_name || auth.user.username}</span></Link>
              <button className="shell-account-logout" type="button" onClick={() => void signOut()} disabled={signingOut} aria-label="Đăng xuất"><LogOut size={16} /><span>{signingOut ? "Đang đăng xuất…" : "Đăng xuất"}</span></button>
            </> : <Link className="shell-account-login" to={loginPath(location.pathname + location.search)}><LogIn size={16} />Đăng nhập</Link>}
          </div>}
          <button type="button" className="shell-theme-button" onClick={toggleTheme} aria-label={themeLabel} title={themeLabel}>{theme === "light" ? <Moon size={18} /> : <Sun size={18} />}</button>
        </header>
        {logoutError && <p className="auth-error" role="alert">{logoutError}</p>}
        <div id="research-content" tabIndex={-1}><div key={location.pathname} className="route-surface">{children}</div></div>
        <nav className="mobile-bottom-bar" aria-label="Điều hướng nhanh">
          {researchLinks.map(({ to, label, icon: Icon }) => <NavLink key={to} to={to} className={({ isActive }) => `mobile-tab${isActive || (to === "/chat" && location.pathname === "/") ? " active" : ""}`}><Icon size={20} aria-hidden="true" /><span>{to === "/news" ? "Tin tức" : label}</span></NavLink>)}
          <button type="button" className={`mobile-tab${moreOpen || toolLinks.some(item => item.to === location.pathname) ? " active" : ""}`} onClick={() => setMoreOpen(true)} aria-haspopup="dialog" aria-expanded={moreOpen}><MoreHorizontal size={21} /><span>Thêm</span></button>
        </nav>
      </div>
      <AccessibleDialog open={moreOpen} onClose={() => setMoreOpen(false)} title="Công cụ & giao diện" variant="sheet">
        {navLinks(toolLinks, "more-navigation")}
        <button type="button" className="more-theme-button" onClick={toggleTheme}>{theme === "light" ? <Moon size={19} /> : <Sun size={19} />}{themeLabel}</button>
        <button type="button" className="more-theme-button" onClick={toggleMotion} aria-pressed={reducedMotion}><Sparkles size={19} />{motionLabel}</button>
      </AccessibleDialog>
    </div>
  );
}
