import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, Suspense } from "react";
import { BrowserRouter, Link, Route, Routes } from "react-router";

import { AppShell } from "../components/AppShell";

const ChatConversationPage = lazy(() => import("../features/chat/ChatConversationPage").then(m => ({default:m.ChatConversationPage})));
const FullMarketDashboard = lazy(() => import("../features/market/FullMarketDashboard").then(m => ({default:m.FullMarketDashboard})));
const FullMarketAssetPage = lazy(() => import("../features/asset/FullMarketAssetPage").then(m => ({default:m.FullMarketAssetPage})));
const PortfolioPage = lazy(() => import("../features/portfolio/PortfolioPage").then(m => ({default:m.PortfolioPage})));
const ConnectionsPage = lazy(() => import("../features/connections/ConnectionsPage").then(m => ({default:m.ConnectionsPage})));
const BacktestPage = lazy(() => import("../features/backtest/BacktestPage").then(m => ({default:m.BacktestPage})));
const EvidencePage = lazy(() => import("../features/evidence/EvidencePage").then(m => ({default:m.EvidencePage})));
const NewsLibraryPage = lazy(() => import("../features/news/NewsLibraryPage").then(m => ({default:m.NewsLibraryPage})));

const queryClient = new QueryClient();

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppShell>
          <Suspense fallback={<main className="page-shell concept-page" aria-busy="true"><div className="workspace-loading" role="status"><span/> Đang mở không gian nghiên cứu…</div></main>}>
          <Routes>
            <Route path="/" element={<ChatConversationPage />} />
            <Route path="/chat" element={<ChatConversationPage />} />
            <Route path="/market" element={<FullMarketDashboard />} />
            <Route path="/news" element={<NewsLibraryPage />} />
            <Route path="/asset/:ticker" element={<FullMarketAssetPage />} />
            <Route path="/portfolio" element={<PortfolioPage />} />
            <Route path="/connections" element={<ConnectionsPage />} />
            <Route path="/backtest" element={<BacktestPage />} />
            <Route path="*" element={<main className="page-shell concept-page"><h1>Không tìm thấy trang</h1><p>Đường dẫn này không có trên website nghiên cứu.</p><Link to="/market">Về thị trường</Link></main>} />
            <Route path="/evidence/:traceId" element={<EvidencePage />} />
          </Routes>
          </Suspense>
        </AppShell>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
