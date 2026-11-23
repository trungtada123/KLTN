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
  PieChart,
  FileText,
  CalendarDays,
  ChevronDown
} from "lucide-react";

import { queryApi } from "../../api/queryApi";
import { ClaimEvidence } from "../news/ClaimEvidence";
import { newsWarningLabel } from "../news/newsWarnings";
import { chatWarnings, finalSynthesisMode, hasSimulatedMarketClaims, newsAnswerText, newsAnswerWarnings, newsProcessingWarnings, processingWarnings, uniqueNewsCounts } from "../news/newsPresentation";
import { Link } from "react-router";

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
  { label: "Tin mới & ảnh hưởng", question: "Tin tức FPT gần đây và sự kiện cũ nào còn ảnh hưởng?", Icon: Clock3 },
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
  const [answeredQuestion, setAnsweredQuestion] = useState("");
  const [result, setResult] = useState<Awaited<ReturnType<typeof queryApi.ask>> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [asOf, setAsOf] = useState("");
  const [snapshotId, setSnapshotId] = useState("");
  const [newsMode, setNewsMode] = useState<"auto" | "live" | "snapshot">("auto");
  const newsCounts = result ? uniqueNewsCounts(result.claims) : { articles: 0, sources: 0 };
  const isNews = result ? newsCounts.articles > 0 || result.dataset_snapshot_id.startsWith("news-") : false;
  const synthesisMode = result ? finalSynthesisMode(result.warnings) : null;
  const readableAnswer = newsAnswerText(answer ?? "", answeredQuestion, result?.claims ?? [], result?.warnings ?? []);
  const processingCodes = result ? isNews ? newsProcessingWarnings(result.warnings) : processingWarnings(result.warnings) : [];
  const visibleWarnings = result ? isNews ? newsAnswerWarnings(result.warnings, readableAnswer) : chatWarnings(result.warnings) : [];

  async function handleAsk(queryText: string) {
    if (!queryText.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const response = await queryApi.ask(queryText.trim(), { asOf: asOf ? new Date(asOf).toISOString() : undefined, snapshotId: snapshotId.trim() || undefined, newsMode: newsMode === "auto" ? undefined : newsMode });
      setAnswer(response.answer);
      setAnsweredQuestion(queryText.trim());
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
                <strong>Tổng hợp bằng AI</strong>. Giới hạn {gemini.data.requests_per_minute} câu/phút và {gemini.data.requests_per_day} câu/ngày.
              </span>
            ) : (
              <span>Trả lời dựa trên nguồn đã đọc; mức xác minh và thời gian được hiển thị theo từng nhận định.</span>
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

        <details>
          <summary>Thời điểm và nguồn tin</summary>
          <label htmlFor="news-mode">Tin tức</label>
          <select id="news-mode" value={newsMode} onChange={(event) => setNewsMode(event.target.value as "auto" | "live" | "snapshot")}>
            <option value="auto">Tự chọn theo câu hỏi</option>
            <option value="live">Cập nhật từ nguồn được duyệt</option>
            <option value="snapshot">Chỉ dùng dữ liệu đã lưu</option>
          </select>
          <label htmlFor="as-of">Phân tích tại thời điểm (giờ máy của bạn)</label>
          <input id="as-of" type="datetime-local" value={asOf} onChange={(event) => setAsOf(event.target.value)} />
          <label htmlFor="snapshot-id">Mã bộ dữ liệu đã chốt (nếu có)</label>
          <input id="snapshot-id" value={snapshotId} onChange={(event) => setSnapshotId(event.target.value)} placeholder="news-..." />
          <p className="muted">Khi chọn thời điểm hoặc bộ dữ liệu cũ, hệ thống chỉ dùng bằng chứng đã lưu, không gọi web.</p>
        </details>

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

          {result && hasSimulatedMarketClaims(result.claims) && (
            <p className="chat-answer-warnings" role="note">Dữ liệu thị trường mô phỏng</p>
          )}
          <MarkdownAnswer text={readableAnswer} />
          {isNews && visibleWarnings.length > 0 && <div className="news-answer-notes" role="note" aria-label="Lưu ý về kết quả">
            {[...new Set(visibleWarnings.map(newsWarningLabel))].map((warning) => <p key={warning}>{warning}</p>)}
          </div>}
          {newsCounts.articles > 0 && (
            <div className="news-answer-meta" aria-label="Nguồn tin">
                <div className="news-answer-count">
                  <FileText size={16} aria-hidden="true" />
                  <span><strong>{newsCounts.articles} bài</strong> từ <strong>{newsCounts.sources} nguồn</strong></span>
                </div>
            </div>
          )}
          {(synthesisMode || processingCodes.length > 0) && (
            <details className="news-processing-details">
              <summary>Chi tiết xử lý</summary>
              {synthesisMode && (
                <div className={`news-synthesis-mode ${synthesisMode.tone === "warning" ? "warning" : ""}`}>
                  <span>Chế độ tổng hợp cuối</span>
                  <strong>{synthesisMode.label}</strong>
                  <small>{synthesisMode.description}</small>
                </div>
              )}
              {processingCodes.length > 0 && <ul>{processingCodes.map((code) => <li key={code}><code>{code}</code></li>)}</ul>}
            </details>
          )}
          {result?.dataset_snapshot_id.startsWith("news-") && <small>Bộ dữ liệu đã chốt: <code>{result.dataset_snapshot_id}</code></small>}
          {result && <Link to={`/evidence/${encodeURIComponent(result.trace_id)}`}>Mở toàn bộ bằng chứng</Link>}
          {result && !isNews && visibleWarnings.length > 0 && <details className="notice warning">
            <summary>Giới hạn dữ liệu của câu trả lời</summary>
            <ul>{visibleWarnings.map((warning) => <li key={warning}>{newsWarningLabel(warning)}</li>)}</ul>
          </details>}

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

          <p className="muted answer-source">Kiểm tra nguồn, ngày công bố và mức xác minh trong các bằng chứng bên dưới.</p>

          {result?.claims && result.claims.length > 0 ? (
            <div className="claim-list">
              <h3 className="section-kicker"><Layers size={14} /> Nguồn dữ liệu và nhận định</h3>
              {newsCounts.articles > 0 ? (
                <details>
                  <summary>Xem {result.claims.length} nhận định và đoạn nguồn để đối chiếu</summary>
                  {result.claims.map((claim, index) => (
                    <ClaimEvidence claim={claim} key={claim.id ?? index} />
                  ))}
                </details>
              ) : result.claims.map((claim, index) => (
                <ClaimEvidence claim={claim} key={claim.id ?? index} />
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
              <span>AI đang tạm hết lượt. Bạn vẫn có thể xem bằng chứng đã truy xuất.</span>
            </div>
          )}
        </section>
      )}
    </main>
  );
}
