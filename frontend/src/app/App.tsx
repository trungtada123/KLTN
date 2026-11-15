import { QueryClient, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { BrowserRouter, Route, Routes } from "react-router";

import { AppShell } from "../components/AppShell";

import { ChatConversationPage } from "../features/chat/ChatConversationPage";
import { MarketDashboard } from "../features/market/MarketDashboard";
import { AssetPage } from "../features/asset/AssetPage";
import { PortfolioPage } from "../features/portfolio/PortfolioPage";
import { ConnectionsPage } from "../features/connections/ConnectionsPage";
import { BacktestPage } from "../features/backtest/BacktestPage";
import { EvidencePage } from "../features/evidence/EvidencePage";
import { NewsLibraryPage } from "../features/news/NewsLibraryPage";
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
        <AppShell>
          <Routes>
            <Route path="/" element={<ChatConversationPage />} />
            <Route path="/chat" element={<ChatConversationPage />} />
            <Route path="/market" element={<MarketDashboard />} />
            <Route path="/news" element={<NewsLibraryPage />} />
            <Route path="/asset/:ticker" element={<AssetPage />} />
            <Route path="/portfolio" element={<PortfolioPage />} />
            <Route path="/connections" element={<ConnectionsPage />} />
            <Route path="/backtest" element={<BacktestPage />} />
            <Route path="/evidence/:traceId" element={<EvidencePage />} />
          </Routes>
        </AppShell>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
