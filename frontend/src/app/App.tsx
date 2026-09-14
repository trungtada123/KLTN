import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Link, NavLink, Route, Routes } from "react-router";

import { ChatPage } from "../features/chat/ChatPage";
import { MarketDashboard } from "../features/market/MarketDashboard";
import { AssetPage } from "../features/asset/AssetPage";
import { PortfolioPage } from "../features/portfolio/PortfolioPage";
import { ConnectionsPage } from "../features/connections/ConnectionsPage";
import { BacktestPage } from "../features/backtest/BacktestPage";
import { EvidencePage } from "../features/evidence/EvidencePage";

const queryClient = new QueryClient();

function PlaceholderPage({ title }: { title: string }) {
  return (
    <main className="page-shell">
      <p className="eyebrow">FinAgent</p>
      <h1>{title}</h1>
      <p className="muted">Route scaffold. Implement this feature behind its API contract.</p>
    </main>
  );
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <header className="topbar">
          <Link className="brand" to="/chat">FinAgent</Link>
          <nav aria-label="Primary navigation">
            <NavLink to="/chat" className={({ isActive }) => isActive ? "active" : undefined}>Chat</NavLink>
            <NavLink to="/market" className={({ isActive }) => isActive ? "active" : undefined}>Thị trường</NavLink>
            <NavLink to="/asset/FPT" className={({ isActive }) => isActive ? "active" : undefined}>Asset</NavLink>
            <NavLink to="/portfolio" className={({ isActive }) => isActive ? "active" : undefined}>Portfolio</NavLink>
            <NavLink to="/connections" className={({ isActive }) => isActive ? "active" : undefined}>Kết nối SSI</NavLink>
            <NavLink to="/backtest" className={({ isActive }) => isActive ? "active" : undefined}>Backtest</NavLink>
          </nav>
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
      </BrowserRouter>
    </QueryClientProvider>
  );
}
