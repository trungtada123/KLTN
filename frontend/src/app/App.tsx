import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Link, Route, Routes } from "react-router";

import { ChatPage } from "../features/chat/ChatPage";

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
            <Link to="/chat">Chat</Link>
            <Link to="/asset/FPT">Asset</Link>
            <Link to="/portfolio">Portfolio</Link>
            <Link to="/backtest">Backtest</Link>
          </nav>
        </header>
        <Routes>
          <Route path="/" element={<ChatPage />} />
          <Route path="/chat" element={<ChatPage />} />
          <Route path="/asset/:ticker" element={<PlaceholderPage title="Asset" />} />
          <Route path="/portfolio" element={<PlaceholderPage title="Portfolio" />} />
          <Route path="/backtest" element={<PlaceholderPage title="Backtest" />} />
          <Route path="/evidence/:traceId" element={<PlaceholderPage title="Evidence" />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
