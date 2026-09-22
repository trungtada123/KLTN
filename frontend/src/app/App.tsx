import { QueryClient, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { BrowserRouter, Link, NavLink, Route, Routes } from "react-router";
import {
  MessageSquare,
  TrendingUp,
  BarChart2,
  PieChart,
  ShieldCheck,
  FlaskConical,
  BookOpen,
  ExternalLink
} from "lucide-react";

import { ChatPage } from "../features/chat/ChatPage";
import { MarketDashboard } from "../features/market/MarketDashboard";
import { AssetPage } from "../features/asset/AssetPage";
import { PortfolioPage } from "../features/portfolio/PortfolioPage";
import { ConnectionsPage } from "../features/connections/ConnectionsPage";
import { BacktestPage } from "../features/backtest/BacktestPage";
import { EvidencePage } from "../features/evidence/EvidencePage";
import { marketApi } from "../api/marketApi";

const queryClient = new QueryClient();

function LiveDataBootstrap() {
  const client = useQueryClient();

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        // Warm the same query keys used by MarketDashboard. React Query will
        // deduplicate this with the page query and retain the live response
        // while the user navigates between research surfaces.
        const session = await client.fetchQuery({
          queryKey: ["ssi-fcdata-session"],
          queryFn: marketApi.startFcdataSession,
          staleTime: 8 * 60_000,
        });
        if (cancelled) return;
        await Promise.all([
          client.prefetchQuery({
            queryKey: ["ssi-securities", session.session_id],
            queryFn: () => marketApi.ssiSecurities(session.session_id),
            staleTime: 60_000,
          }),
          client.prefetchQuery({
            queryKey: ["ssi-quotes", session.session_id],
            queryFn: () => marketApi.ssiQuotes(session.session_id),
            staleTime: 30_000,
          }),
        ]);
      } catch {
        // The consuming screens show the actionable SSI/live-state error.
        // Bootstrap must not prevent the rest of the shell from rendering.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [client]);

  return null;
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <LiveDataBootstrap />
      <BrowserRouter>
        <div className="app-frame">
          <aside className="side-rail">
            <div className="rail-brand-block">
              <Link className="brand" to="/chat" aria-label="Astro Fi, về trang hỏi đáp">
                <span className="brand-logo-badge" aria-hidden="true">
                  <svg viewBox="0 0 24 24" role="presentation"><path d="M5 16.8 9.6 7h3.1l-4.6 9.8H5Zm5.8 0 4.7-9.8h3.1l-4.7 9.8h-3.1ZM8.8 13h8.5v2.2H8.8V13Z" /></svg>
                </span>
                <span>Astro Fi</span>
              </Link>
              <span className="rail-edition">Evidence-first market intelligence</span>
            </div>

            <div className="rail-rule" />
            <p className="rail-section-label">Làm việc</p>
            <nav aria-label="Điều hướng chính" className="rail-nav">
              <NavLink to="/chat" className={({ isActive }) => (isActive ? "active" : undefined)}>
                <MessageSquare size={17} />
                <span>Hỏi Astro Fi</span>
              </NavLink>
              <NavLink to="/market" className={({ isActive }) => (isActive ? "active" : undefined)}>
                <TrendingUp size={17} />
                <span>Thị trường</span>
              </NavLink>
              <NavLink to="/asset/FPT" className={({ isActive }) => (isActive ? "active" : undefined)}>
                <BarChart2 size={17} />
                <span>Cổ phiếu</span>
              </NavLink>
              <NavLink to="/portfolio" className={({ isActive }) => (isActive ? "active" : undefined)}>
                <PieChart size={17} />
                <span>Danh mục</span>
              </NavLink>
            </nav>

            <p className="rail-section-label rail-section-secondary">Công cụ</p>
            <nav aria-label="Công cụ" className="rail-nav">
              <NavLink to="/connections" className={({ isActive }) => (isActive ? "active" : undefined)}>
                <ShieldCheck size={17} />
                <span>Kết nối SSI</span>
              </NavLink>
              <NavLink to="/backtest" className={({ isActive }) => (isActive ? "active" : undefined)}>
                <FlaskConical size={17} />
                <span>Backtest</span>
              </NavLink>
            </nav>

            <div className="rail-bottom">
              <div className="rail-source-mark">
                <BookOpen size={15} />
                <div>
                  <strong>Notebook</strong>
                  <span>Trace mọi nhận định</span>
                </div>
              </div>
              <div className="rail-live-status">
                <span className="pulsing-dot" />
                <span>SSI đang cập nhật</span>
              </div>
            </div>
          </aside>

          <div className="app-content">
            <header className="topbar">
              <div className="mobile-brand">
                <Link className="brand" to="/chat">
                  <span className="brand-logo-badge" aria-hidden="true">
                    <svg viewBox="0 0 24 24" role="presentation"><path d="M5 16.8 9.6 7h3.1l-4.6 9.8H5Zm5.8 0 4.7-9.8h3.1l-4.7 9.8h-3.1ZM8.8 13h8.5v2.2H8.8V13Z" /></svg>
                  </span>
                  <span>Astro Fi</span>
                </Link>
              </div>
              <div className="topbar-context">
                <span className="topbar-context-mark" aria-hidden="true" />
                <span>Sổ nghiên cứu thị trường</span>
                <span className="topbar-divider" />
                <span className="topbar-date">Dữ liệu có thể truy vết</span>
              </div>
              <div className="topbar-right">
                <div className="live-indicator-pill" title="SSI FastConnect Data Stream">
                  <span className="pulsing-dot" />
                  <span>SSI đang cập nhật</span>
                </div>
                <a className="topbar-help" href="/connections" aria-label="Mở kết nối SSI">
                  <ExternalLink size={15} />
                </a>
              </div>
            </header>
            <Routes>
              <Route path="/" element={<ChatPage />} />
              <Route path="/chat" element={<ChatPage />} />
              <Route path="/market" element={<MarketDashboard />} />
              <Route path="/asset/:ticker" element={<AssetPage />} />
              <Route path="/portfolio" element={<PortfolioPage />} />
              <Route path="/connections" element={<ConnectionsPage />} />
              <Route path="/backtest" element={<BacktestPage />} />
              <Route path="/evidence/:traceId" element={<EvidencePage />} />
            </Routes>
          </div>
        </div>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
