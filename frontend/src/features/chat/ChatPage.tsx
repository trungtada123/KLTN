import { FormEvent, type ReactNode, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { queryApi } from "../../api/queryApi";

function MarkdownAnswer({ text }: { text: string }) {
  const renderInline = (value: string) => value.split(/(\*\*[^*]+\*\*)/g).map((part, index) => part.startsWith("**") && part.endsWith("**") ? <strong key={index}>{part.slice(2, -2)}</strong> : part);
  const lines = text.split(/\r?\n/);
  const nodes: ReactNode[] = [];
  let bullets: ReactNode[] = [];
  const flush = () => { if (bullets.length) { nodes.push(<ul key={`list-${nodes.length}`}>{bullets}</ul>); bullets = []; } };
  lines.forEach((line, index) => { const trimmed = line.trim(); if (!trimmed) { flush(); return; } if (/^[-*]\s+/.test(trimmed)) { bullets.push(<li key={index}>{renderInline(trimmed.replace(/^[-*]\s+/, ""))}</li>); } else { flush(); nodes.push(<p key={index}>{renderInline(trimmed)}</p>); } });
  flush();
  return <div className="markdown-answer">{nodes}</div>;
}

export function ChatPage() {
  const gemini = useQuery({ queryKey: ["gemini-status"], queryFn: queryApi.geminiStatus, staleTime: 60_000 });
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<string | null>(null);
  const [result, setResult] = useState<Awaited<ReturnType<typeof queryApi.ask>> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!question.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const response = await queryApi.ask(question.trim());
      setAnswer(response.answer);
      setResult(response);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Không thể gọi API query");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page-shell chat-page">
      <section className="hero-copy">
        <p className="eyebrow">Evidence-grounded financial analysis</p>
        <h1>Ask the market with traceable evidence.</h1>
        <p className="muted">Agent hiện có: Market (giá, lịch sử, technical). Gemini chỉ bật khi backend đã cấu hình key; dữ liệu gốc vẫn được kiểm chứng từ SSI.</p>
        <div className="agent-chips" aria-label="Các khả năng của FinAgent"><span>Giá realtime</span><span>Lịch sử OHLCV</span><span>Technical</span><span>Evidence trace</span></div>
        <p className="notice">{gemini.data?.enabled ? `Gemini ${gemini.data.model} · giới hạn ${gemini.data.requests_per_minute}/phút, ${gemini.data.requests_per_day}/ngày` : "Gemini đang tắt · Chat dùng đường truy vấn an toàn"}</p>
      </section>
      <form className="query-form" onSubmit={submit}>
        <label htmlFor="question">Question</label>
        <textarea
          id="question"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="Ví dụ: Giá FPT trong phiên gần nhất là bao nhiêu?"
          rows={4}
        />
        <button type="submit" disabled={busy || !question.trim()}>
          {busy ? "Đang xử lý..." : "Hỏi FinAgent"}
        </button>
      </form>
      {error && <p className="error-banner" role="alert">{error}</p>}
      {answer && (
        <section className="answer-panel" aria-live="polite">
          <div className="answer-title"><div><p className="eyebrow">FinAgent · Market insight</p><h2>Kết quả phân tích</h2></div><span className={`status-pill ${result?.status === "success" ? "" : "warning"}`}>{result?.status}</span></div>
          <MarkdownAnswer text={answer} />
          {(() => { const value = result?.claims?.[0]?.value; if (!value || typeof value !== "object" || Array.isArray(value)) return null; const data = value as Record<string, unknown>; const labels: Record<string, string> = { from: "Từ ngày", to: "Đến ngày", start_close: "Giá đầu kỳ", latest_close: "Giá hiện tại", change_pct: "Biến động", high: "Cao nhất", low: "Thấp nhất", bars: "Số phiên" }; return <div className="insight-grid">{Object.entries(labels).filter(([key]) => data[key] !== undefined).map(([key, label]) => <div className="insight-item" key={key}><span>{label}</span><strong>{key === "change_pct" ? `${Number(data[key]).toFixed(2)}%` : key === "bars" ? String(data[key]) : typeof data[key] === "number" ? Number(data[key]).toLocaleString("vi-VN") : String(data[key])}</strong></div>)}</div>; })()}
          <div className="trace-meta">
            <span className="muted">Snapshot: {result?.dataset_snapshot_id}</span>
            <span className="muted">Trace: {result?.trace_id}</span>
          </div>
          {result?.claims.length ? <div className="claim-list"><p className="eyebrow">Evidence</p>{result.claims.map((claim) => <article className="claim-card" key={claim.id ?? `${claim.ticker}-${claim.metric}`}><strong>{claim.ticker} · {claim.metric}</strong><span>Giá trị: {String(claim.value)}</span><small>Nguồn: {claim.source} · available_at: {claim.available_at}</small></article>)}</div> : <p className="muted">Chưa có claim đủ điều kiện để hiển thị.</p>}
          {!!result?.warnings.length && <small className="muted">Cảnh báo: {result.warnings.join(" · ")}</small>}
        </section>
      )}
    </main>
  );
}
