import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, Suspense } from "react";
import { BrowserRouter, Link, Route, Routes } from "react-router";

import { AppShell } from "../components/AppShell";
import { AccountPage, LoginPage, RegisterPage } from "../features/auth/AuthPages";
import { AuthProvider, RequireAccount, useAuth } from "../features/auth/AuthSession";

const ChatConversationPage = lazy(() => import("../features/chat/ChatConversationPage").then((module) => ({ default: module.ChatConversationPage })));
const FullMarketDashboard = lazy(() => import("../features/market/FullMarketDashboard").then((module) => ({ default: module.FullMarketDashboard })));
const FullMarketAssetPage = lazy(() => import("../features/asset/FullMarketAssetPage").then((module) => ({ default: module.FullMarketAssetPage })));
const PortfolioPage = lazy(() => import("../features/portfolio/PortfolioPage").then((module) => ({ default: module.PortfolioPage })));
const ConnectionsPage = lazy(() => import("../features/connections/ConnectionsPage").then((module) => ({ default: module.ConnectionsPage })));
const BacktestPage = lazy(() => import("../features/backtest/BacktestPage").then((module) => ({ default: module.BacktestPage })));
const EvidencePage = lazy(() => import("../features/evidence/EvidencePage").then((module) => ({ default: module.EvidencePage })));
const NewsLibraryPage = lazy(() => import("../features/news/NewsLibraryPage").then((module) => ({ default: module.NewsLibraryPage })));

const queryClient = new QueryClient();

function ApplicationRoutes() {
  const auth = useAuth();
  // Unmount private views and active chat streams whenever the owner changes.
  return <Routes key={auth.user?.id ?? "guest"}>
    <Route path="/" element={<ChatConversationPage />} />
    <Route path="/chat" element={<ChatConversationPage />} />
    <Route path="/market" element={<FullMarketDashboard />} />
    <Route path="/news" element={<NewsLibraryPage />} />
    <Route path="/asset/:ticker" element={<FullMarketAssetPage />} />
    <Route path="/portfolio" element={<RequireAccount><PortfolioPage /></RequireAccount>} />
    <Route path="/connections" element={<ConnectionsPage />} />
    <Route path="/backtest" element={<BacktestPage />} />
    <Route path="/evidence/:traceId" element={<EvidencePage />} />
    <Route path="/login" element={<LoginPage />} />
    <Route path="/register" element={<RegisterPage />} />
    <Route path="/account" element={<RequireAccount><AccountPage /></RequireAccount>} />
    <Route path="*" element={<main className="page-shell concept-page">
      <h1>Không tìm thấy trang</h1>
      <p>Đường dẫn này không có trên website nghiên cứu.</p>
      <Link to="/market">Về thị trường</Link>
    </main>} />
  </Routes>;
}

const loadingPage = <main className="page-shell concept-page" aria-busy="true">
  <div className="workspace-loading" role="status"><span /> Đang mở không gian nghiên cứu…</div>
</main>;

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AuthProvider>
          <AppShell>
            <Suspense fallback={loadingPage}><ApplicationRoutes /></Suspense>
          </AppShell>
        </AuthProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
