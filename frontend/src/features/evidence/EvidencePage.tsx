import { MarketSqlTrace } from "../chat/MarketSqlTrace";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import {
  ShieldCheck,
  ArrowLeft,
  Database,
  AlertCircle,
  Layers
} from "lucide-react";

import { queryApi } from "../../api/queryApi";
import { MarkdownAnswer } from "../chat/ChatConversationPage";
import { queryProgressLabel } from "../chat/queryProgress";
import { ClaimEvidence } from "../news/ClaimEvidence";
import { newsWarningLabel, sectionWarnings } from "../news/newsWarnings";
import { compactLegacyNewsAnswer, hasSimulatedMarketClaims, nonSynthesisWarnings } from "../news/newsPresentation";

export function EvidencePage() {
  const { traceId = "" } = useParams();
  const trace = useQuery({
    queryKey: ["trace", traceId],
    queryFn: () => queryApi.trace(traceId),
    enabled: Boolean(traceId),
  });

  if (trace.isLoading) {
    return (
      <main className="page-shell evidence-page concept-page concept-evidence-page">
        <section className="state-panel state-loading" aria-live="polite">
          <div className="state-mark"><ShieldCheck size={22} /></div>
          <div>
            <p className="state-label">Trace / đang đọc</p>
            <h2>Đang mở sổ bằng chứng</h2>
            <p className="muted">Astro Fi đang tìm snapshot và các claim đã được khóa tại thời điểm truy vấn.</p>
          </div>
        </section>
      </main>
    );
  }

  if (trace.isError || !trace.data) {
    return (
      <main className="page-shell evidence-page concept-page concept-evidence-page">
        <section className="state-panel state-error" role="alert">
          <div className="state-mark"><AlertCircle size={22} /></div>
          <div>
            <p className="state-label">Trace / không tìm thấy</p>
            <h2>Mã truy vết không hợp lệ</h2>
            <p className="muted">Snapshot này không còn tồn tại hoặc phiên truy vấn chưa ghi đủ bằng chứng.</p>
            <Link to="/chat" className="secondary-button" style={{ marginTop: 18 }}>
              Quay lại Chat
            </Link>
          </div>
        </section>
      </main>
    );
  }

  const result = trace.data;
  const containsSimulation = hasSimulatedMarketClaims(result.claims)
    || (result.sections ?? []).some((section) => section.service === "market" && hasSimulatedMarketClaims(section.claims));
  const readableAnswer = compactLegacyNewsAnswer(result.answer);
  const answer = result.status !== "success" && result.claims.length === 0
    ? queryProgressLabel(readableAnswer)
    : readableAnswer;
  const visibleWarnings = nonSynthesisWarnings([...result.warnings, ...(result.sections ?? []).flatMap(sectionWarnings)]);

  return (
    <main className="page-shell evidence-page concept-page concept-evidence-page">
      <header className="concept-page-heading">
        <div>
          <Link to="/chat" className="concept-back-link"><ArrowLeft size={14} /> Hỏi đáp</Link>
          <p className="concept-eyebrow">Sổ nguồn · {result.claims.length} nhận định</p>
          <h1>Bằng chứng</h1>
          <p className="concept-page-subtitle">Câu trả lời, nguồn được ghi nhận và mốc thời gian tại phiên nghiên cứu.</p>
        </div>
        <span className="concept-evidence-status"><ShieldCheck size={15} /> Dữ liệu truy vết</span>
      </header>

      <div className="notice concept-evidence-link-notice" role="note">
        <Database size={16} />
        <span>{result.owner_scoped
          ? "Nguồn của cuộc trò chuyện riêng. Chỉ phiên có quyền truy cập cuộc trò chuyện mới mở được đường dẫn này."
          : "Đường dẫn này có thể được mở bởi bất kỳ ai có URL. Hãy cân nhắc trước khi chia sẻ nội dung nghiên cứu."}</span>
      </div>

      <section className="panel concept-evidence-answer" aria-label="Câu trả lời đầy đủ">
        <div className="panel-heading"><h2>Câu trả lời</h2></div>
        {containsSimulation && <p className="chat-answer-warnings" role="note">Dữ liệu thị trường mô phỏng</p>}
        <MarkdownAnswer text={answer} />
      </section>

      {result.sections?.map(section => <MarketSqlTrace key={section.task_id} section={section} />)}
      <section className="panel concept-evidence-claims" aria-label="Nhận định và bằng chứng">
        <div className="panel-heading">
          <h2>
            <Layers size={18} color="var(--brand)" /> Nhận định và nguồn
          </h2>
          <span className="muted">Mức hỗ trợ được ghi riêng cho từng nhận định</span>
        </div>

        <div className="claim-list">
          {result.claims.length === 0 ? (
            <p className="muted" style={{ padding: "20px 0", textAlign: "center" }}>
              Chưa có claim nào được ghi nhận cho phiên này.
            </p>
          ) : (
            result.claims.map((claim, index) => {
              const spans = claim.evidence ?? [];
              const hasTechnicalDetails = Boolean(
                claim.id || claim.dataset_snapshot_id || claim.evidence_ids?.length || spans.some((span) =>
                  span.source_document_id || span.char_start != null || span.char_end != null || span.source_hash || span.content_hash,
                ),
              );
              return (
                <div className="concept-evidence-claim" key={claim.id ?? index}>
                  <ClaimEvidence claim={claim} />
                  {hasTechnicalDetails && (
                    <details className="concept-evidence-technical">
                      <summary>Thông tin đối chiếu kỹ thuật</summary>
                      <dl>
                        {claim.id && <div><dt>Mã nhận định</dt><dd><code>{claim.id}</code></dd></div>}
                        {claim.dataset_snapshot_id && <div><dt>Snapshot</dt><dd><code>{claim.dataset_snapshot_id}</code></dd></div>}
                        {claim.evidence_ids?.map((id) => <div key={id}><dt>Mã bằng chứng</dt><dd><code>{id}</code></dd></div>)}
                        {spans.map((span, spanIndex) => (
                          <div key={`${span.source_document_id ?? "source"}-${spanIndex}`}>
                            <dt>{span.source ?? `Nguồn ${spanIndex + 1}`}</dt>
                            <dd>
                              {span.source_document_id && <span>Mã tài liệu <code>{span.source_document_id}</code> </span>}
                              {(span.char_start != null || span.char_end != null) && <span>Vị trí ký tự <code>{span.char_start ?? "—"}–{span.char_end ?? "—"}</code> </span>}
                              {span.source_hash && <span>Hash nguồn <code>{span.source_hash}</code> </span>}
                              {span.content_hash && <span>Hash nội dung <code>{span.content_hash}</code></span>}
                            </dd>
                          </div>
                        ))}
                      </dl>
                    </details>
                  )}
                </div>
              );
            })
          )}
        </div>
      </section>

      <details className="concept-run-identifiers">
        <summary>Mã truy vết và snapshot</summary>
        <dl>
          <div><dt>Trace ID</dt><dd><code>{result.trace_id}</code></dd></div>
          <div><dt>Dataset snapshot</dt><dd><code>{result.dataset_snapshot_id}</code></dd></div>
          {result.warnings.length > 0 && <div><dt>Mã xử lý</dt><dd>{result.warnings.map((warning, index) => <code key={`${warning}-${index}`}>{warning}{index < result.warnings.length - 1 ? ", " : ""}</code>)}</dd></div>}
        </dl>
      </details>

      {visibleWarnings.length > 0 && (
        <div className="notice warning concept-evidence-warnings">
          <AlertCircle size={16} />
          <span>Cảnh báo hệ thống: {Array.from(new Set(visibleWarnings.map(newsWarningLabel))).join(" ")}</span>
        </div>
      )}
    </main>
  );
}
