import { FormEvent, KeyboardEvent, type ReactNode, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Bot,
  Send,
  AlertCircle,
  CheckCircle2,
  Layers,
  Cpu,
  ArrowRight,
  TrendingUp,
  Clock3,
  BarChart2,
  PieChart
} from "lucide-react";

import { queryApi } from "../../api/queryApi";

function MarkdownAnswer({ text }: { text: string }) {
  const renderInline = (value: string) =>
    value.replace(/\\([*_#`])/g, "$1")
      .split(/(\*\*[^*]+\*\*|`[^`]+`)/g)
      .map((part, index) =>
        part.startsWith("**") && part.endsWith("**") ? (
          <strong key={index}>{part.slice(2, -2)}</strong>
        ) : part.startsWith("`") && part.endsWith("`") ? (
          <code key={index}>{part.slice(1, -1)}</code>
        ) : (
          part
        ),
      );
  const lines = text.split(/\r?\n/);
  const nodes: ReactNode[] = [];
  let bullets: ReactNode[] = [];
  const flush = () => {
    if (bullets.length) {
      nodes.push(<ul key={`list-${nodes.length}`}>{bullets}</ul>);
      bullets = [];
    }
  };
  lines.forEach((line, index) => {
    const trimmed = line.trim();
    if (!trimmed) {
      flush();
      return;
    }
    if (/^[-*]\s+/.test(trimmed)) {
      bullets.push(<li key={index}>{renderInline(trimmed.replace(/^[-*]\s+/, ""))}</li>);
    } else if (/^#{1,3}\s+/.test(trimmed)) {
      flush();
      const level = Math.min(3, (trimmed.match(/^#+/)?.[0].length ?? 1));
      const Heading = level === 1 ? "h3" : "h4";
      nodes.push(<Heading key={index}>{renderInline(trimmed.replace(/^#{1,3}\s+/, ""))}</Heading>);
    } else if (/^\d+[.)]\s+/.test(trimmed)) {
      flush();
      nodes.push(<p key={index}>{renderInline(trimmed.replace(/^\d+[.)]\s+/, ""))}</p>);
    } else {
      flush();
      nodes.push(<p key={index}>{renderInline(trimmed)}</p>);
    }
  });
  flush();
  return <div className="markdown-answer">{nodes}</div>;
}

const QUICK_PROMPTS = [
  { label: "Giá realtime", question: "Giá FPT trong phiên gần nhất là bao nhiêu?", Icon: TrendingUp },
  { label: "Chỉ báo kỹ thuật", question: "Chỉ số kỹ thuật SMA20 và RSI của VCB hiện tại?", Icon: BarChart2 },
  { label: "Lịch sử OHLCV", question: "Tổng hợp biến động giá của HPG trong 1 tháng qua", Icon: Clock3 },
  { label: "So sánh nhóm ngành", question: "Tình hình nhóm cổ phiếu Chứng khoán SSI, VND hôm nay", Icon: PieChart },
];

export function ChatPage() {
  const gemini = useQuery({
    queryKey: ["gemini-status"],
    queryFn: queryApi.geminiStatus,
    staleTime: 60_000,
  });
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<string | null>(null);
  const [result, setResult] = useState<Awaited<ReturnType<typeof queryApi.ask>> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function handleAsk(queryText: string) {
    if (!queryText.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const response = await queryApi.ask(queryText.trim());
      setAnswer(response.answer);
      setResult(response);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Không thể gọi API query");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void handleAsk(question);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void handleAsk(question);
    }
  }

  return (
    <main className="page-shell chat-page">
      <section className="hero-copy">
        <p className="section-kicker">Nghiên cứu có thể truy vết</p>
        <h1>Hỏi Astro Fi</h1>
        <p className="muted">
          Nghiên cứu thị trường với dữ liệu có thể truy vết.
        </p>

        <p className="quick-prompts-label">Gợi ý câu hỏi phân tích nhanh</p>
        <div className="quick-prompts">
          {QUICK_PROMPTS.map(({ label, question: prompt, Icon }) => (
            <button
              key={label}
              type="button"
              className="prompt-chip"
              onClick={() => {
                setQuestion(prompt);
                void handleAsk(prompt);
              }}
            >
              <Icon size={15} aria-hidden="true" />
              <span>{label}</span>
              <ArrowRight size={12} />
            </button>
          ))}
        </div>

        <div className="notice">
          <Cpu size={18} />
          <div>
            {gemini.data?.enabled ? (
              <span>
                <strong>Đang dùng Gemini {gemini.data.model}</strong>. Giới hạn {gemini.data.requests_per_minute} câu/phút và {gemini.data.requests_per_day} câu/ngày.
              </span>
            ) : (
              <span>Chế độ an toàn đang bật (Rule-engine). Dữ liệu đối soát trực tiếp từ SSI FCData.</span>
            )}
          </div>
        </div>
      </section>

      <form className="query-form" onSubmit={submit}>
        <div className="panel-heading" style={{ margin: 0, paddingBottom: 10 }}>
          <h2>
            <Bot size={20} color="var(--brand)" /> Hỏi về thị trường
          </h2>
          <span className="status-pill">
            <span className="status-dot" /> Sẵn sàng
          </span>
        </div>

        <label htmlFor="question" style={{ display: "none" }}>
          Câu hỏi
        </label>
        <textarea
          id="question"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Ví dụ: Giá FPT trong phiên gần nhất là bao nhiêu? Phân tích xu hướng kỹ thuật VCB..."
          rows={4}
        />

        <div className="query-form-footer">
          <span className="query-hint">Mẹo: Nhấn Ctrl + Enter để gửi nhanh</span>
          <button type="submit" disabled={busy || !question.trim()}>
            {busy ? (
              <>Đang xử lý...</>
            ) : (
              <>
                <span>Gửi câu hỏi</span>
                <Send size={15} />
              </>
            )}
          </button>
        </div>
      </form>

      {error && (
        <div className="error-banner" role="alert" style={{ gridColumn: "1 / -1" }}>
          <AlertCircle size={18} />
          <span>{error}</span>
        </div>
      )}

      {answer && (
        <section className="answer-panel" aria-live="polite">
          <div className="answer-header">
            <div>
              <h2 style={{ fontSize: "1.4rem", margin: 0, fontFamily: "var(--font-display)" }}>
                Kết quả phân tích & Bằng chứng
              </h2>
            </div>
            <span
              className={`status-pill ${
                result?.status === "success" ? "" : "warning"
              }`}
            >
              {result?.status === "success" ? (
                <>
                  <CheckCircle2 size={14} /> Hoàn thành
                </>
              ) : (
                result?.status
              )}
            </span>
          </div>

          <MarkdownAnswer text={answer} />

          {(() => {
            const value = result?.claims?.[0]?.value;
            if (!value || typeof value !== "object" || Array.isArray(value)) return null;
            const data = value as Record<string, unknown>;
            const labels: Record<string, string> = {
              from: "Từ ngày",
              to: "Đến ngày",
              start_close: "Giá đầu kỳ",
              latest_close: "Giá hiện tại",
              change_pct: "Biến động",
              high: "Cao nhất",
              low: "Thấp nhất",
              bars: "Số phiên",
            };
            return (
              <div className="insight-grid">
                {Object.entries(labels)
                  .filter(([key]) => data[key] !== undefined)
                  .map(([key, label]) => (
                    <div className="insight-item" key={key}>
                      <span>{label}</span>
                      <strong>
                        {key === "change_pct"
                          ? `${Number(data[key]).toFixed(2)}%`
                          : key === "bars"
                          ? String(data[key])
                          : typeof data[key] === "number"
                          ? Number(data[key]).toLocaleString("vi-VN")
                          : String(data[key])}
                      </strong>
                    </div>
                  ))}
              </div>
            );
          })()}

          <p className="muted answer-source">Nguồn dữ liệu SSI FCData. Chỉ hiển thị số liệu đã đối soát.</p>

          {result?.claims && result.claims.length > 0 ? (
            <div className="claim-list">
              <h3 className="section-kicker"><Layers size={14} /> Nguồn dữ liệu và các khẳng định kiểm chứng</h3>
              {result.claims.map((claim) => (
                <article
                  className="claim-card"
                  key={claim.id ?? `${claim.ticker}-${claim.metric}`}
                >
                  <strong>
                    {claim.ticker} — {claim.metric}
                  </strong>
                  <span>{typeof claim.value === "object" ? "Số liệu đã dùng để tính câu trả lời" : `Giá trị: ${String(claim.value)}`}</span>
                  <small>Nguồn: SSI FCData</small>
                </article>
              ))}
            </div>
          ) : (
            <p className="muted" style={{ marginTop: 16 }}>
              Chưa có claim đủ điều kiện để hiển thị.
            </p>
          )}

          {result?.warnings.includes("gemini_rate_limit") && (
            <div className="notice warning" style={{ marginTop: 16 }}>
              <AlertCircle size={16} />
              <span>Gemini đang tạm hết lượt. Câu trả lời vẫn dùng dữ liệu SSI đã đối soát.</span>
            </div>
          )}
        </section>
      )}
    </main>
  );
}
