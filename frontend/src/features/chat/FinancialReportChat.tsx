import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { FileText, Maximize2, Minimize2, Minus, Plus, Send } from "lucide-react";

import {
  financialReportsApi,
  FinancialReportsError,
  type FinancialFollowup,
  type FinancialReportCitation,
  type FinancialReportSource,
  type FinancialReportTurn,
  type FinancialVerifiedFact,
  type FinancialSourceBox,
  type FinancialSourceContext,
} from "../../api/financialReportsApi";
import { AccessibleDialog } from "../../components/AccessibleDialog";
import type { FinancialStop } from "../../types/api";
import { queryProgressLabel } from "./queryProgress";

const STATUS_LABELS: Record<FinancialReportTurn["status"], string> = {
  clarify: "Cần làm rõ",
  draft: "Cần kiểm tra lại",
  partial: "Cần kiểm tra lại",
  insufficient_evidence: "Chưa đủ bằng chứng",
  review_required: "Cần kiểm tra lại",
  temporarily_unavailable: "Tạm thời chưa xử lý được",
};

export const FINANCIAL_STOP_LABELS: Record<FinancialStop, string> = {
  report_missing: "Thiếu báo cáo được yêu cầu",
  report_unresolved: "Chưa xác định được báo cáo phù hợp",
  pdf_unavailable: "Chưa đọc được báo cáo",
  insufficient_evidence: "Chưa đủ căn cứ trong báo cáo",
  analysis_unavailable: "Phân tích báo cáo bị gián đoạn",
  draft_unverified: "Chưa hoàn tất phần diễn đạt",
};

type FinancialRetry = { label: string; submit: () => void };
type FinancialReply = (text: string, followup: FinancialFollowup) => void;
type FinancialSourceSelection = {
  result: FinancialReportTurn;
  citation: FinancialReportCitation;
};

function sourceDocumentKey(result: FinancialReportTurn) {
  return result.document_id ?? result.turn_id;
}

function sourceIdentity(result: FinancialReportTurn, citation: FinancialReportCitation) {
  return JSON.stringify([sourceDocumentKey(result), citation.source_id]);
}

function sourceQuoteKey(result: FinancialReportTurn, citation: FinancialReportCitation) {
  return JSON.stringify([sourceDocumentKey(result), citation.page, citation.quote.trim().replace(/\s+/g, " ")]);
}

export function relatedFinancialSources(results: FinancialReportTurn[], excludedSources = results): FinancialSourceSelection[] {
  const verifiedIds = new Set<string>();
  const verifiedQuotes = new Set<string>();
  for (const result of excludedSources) {
    for (const citation of result.citations) {
      verifiedIds.add(sourceIdentity(result, citation));
      verifiedQuotes.add(sourceQuoteKey(result, citation));
    }
  }
  const byIdentity = new Map<string, FinancialSourceSelection>();
  for (const result of results) {
    for (const citation of result.candidate_sources ?? []) {
      const identity = sourceIdentity(result, citation);
      if (!citation.quote.trim() || verifiedIds.has(identity) || verifiedQuotes.has(sourceQuoteKey(result, citation))) continue;
      const existing = byIdentity.get(identity);
      if (!existing || (!existing.result.candidate_pdf_available && result.candidate_pdf_available)) {
        byIdentity.set(identity, { result, citation });
      }
    }
  }
  const byQuote = new Map<string, FinancialSourceSelection>();
  for (const entry of byIdentity.values()) {
    const key = sourceQuoteKey(entry.result, entry.citation);
    const existing = byQuote.get(key);
    if (!existing || (!existing.result.candidate_pdf_available && entry.result.candidate_pdf_available)) {
      byQuote.set(key, entry);
    }
  }
  return [...byQuote.values()];
}

export function financialSourceErrorMessage(error: unknown, action: "preview" | "pdf"): string {
  if (error instanceof FinancialReportsError && (
    error.status === 410 || error.code === "FINANCIAL_REPORT_TURN_NOT_FOUND"
  )) {
    return "Liên kết nguồn đã hết hạn hoặc không còn truy cập được. Gửi lại câu hỏi để mở nguồn mới.";
  }
  return action === "preview" ? "Chưa mở được ảnh trang và vị trí trích dẫn." : "Chưa mở được bản PDF đầy đủ.";
}

function reportContextLabel(title: string | undefined, period: string | undefined, citation: FinancialReportCitation) {
  const sourceTitle = title?.trim();
  const sourcePeriod = period?.trim();
  return [
    sourceTitle,
    sourcePeriod && !sourceTitle?.toLocaleLowerCase("vi").includes(sourcePeriod.toLocaleLowerCase("vi")) ? sourcePeriod : undefined,
    sourceLabel(citation, ""),
  ].filter(Boolean).join(" · ");
}

function verifiedFactWithSource(result: FinancialReportTurn): FinancialVerifiedFact | undefined {
  const fact = result.verified_fact;
  if (result.status !== "partial" || !fact) return undefined;
  return result.citations.some((citation) => citation.source_id === fact.source_id) ? fact : undefined;
}

function FinancialFactEvidence({ fact }: { fact: FinancialVerifiedFact }) {
  const context = [fact.company, fact.scope, fact.date].filter(Boolean).join(" · ");
  return (
    <div className="financial-verified-fact" role="group" aria-label="Số liệu đã đối chiếu với PDF">
      <p className="muted">Số liệu đã đối chiếu với PDF</p>
      <p><strong>{fact.metric}</strong></p>
      <p className="financial-verified-value">{fact.amount} {fact.unit}</p>
      <p className="muted">{context}</p>
    </div>
  );
}

export function FinancialReportAnswer({ result, pending }: { result: FinancialReportTurn; pending?: boolean }) {
  const verifiedFact = verifiedFactWithSource(result);
  return (
    <>
      <p className="financial-report-status">{STATUS_LABELS[result.status]}</p>
      <div className="financial-report-answer" aria-live={pending || result.status === "temporarily_unavailable" ? "polite" : undefined}>{publicReportAnswer(result)}</div>
      {verifiedFact && <FinancialFactEvidence fact={verifiedFact} />}
    </>
  );
}

function sourceLabel(citation: FinancialReportCitation, metric = citation.metric) {
  return [
    metric?.trim(),
    citation.page ? `Trang ${citation.page}` : "Chưa xác định trang",
    citation.col != null ? `Cột ${citation.col}` : null,
  ].filter(Boolean).join(" · ");
}

function publicReportAnswer(result: FinancialReportTurn): string {
  if (result.status === "temporarily_unavailable" || (result.status === "partial" && result.ai_processing?.answer === null)) {
    return queryProgressLabel(result.answer);
  }
  return result.answer;
}

function citationButtonLabel(citation: FinancialReportCitation, metric = citation.metric) {
  return [
    "Mở nguồn PDF",
    metric?.trim(),
    citation.page ? `Trang ${citation.page}` : null,
    citation.col != null ? `Cột ${citation.col}` : null,
  ].filter(Boolean).join(" · ");
}

type NumberedSource = FinancialSourceSelection & { number: number };
type CitationGroup = [NumberedSource, ...NumberedSource[]];

function citationIdentity(result: FinancialReportTurn, sourceId: string) {
  return JSON.stringify([result.turn_id, result.revision, sourceId]);
}

function groupVerifiedCitations(sources: NumberedSource[]): CitationGroup[] {
  const groups: CitationGroup[] = [];
  const narrativePages = new Map<string, CitationGroup>();
  for (const source of sources) {
    const { result, citation } = source;
    if (!citation.page || citation.table_id || citation.row != null || citation.col != null) {
      groups.push([source]);
      continue;
    }
    const key = JSON.stringify([sourceDocumentKey(result), citation.page]);
    const pageGroup = narrativePages.get(key);
    if (pageGroup) {
      pageGroup.push(source);
    } else {
      const first: CitationGroup = [source];
      narrativePages.set(key, first);
      groups.push(first);
    }
  }
  return groups;
}

function validBoxes(boxes: FinancialSourceBox[]) {
  return boxes.slice(0, 256).filter(({ x, y, w, h }) => [x, y, w, h].every(Number.isFinite)
    && x >= 0 && y >= 0 && w > 0 && h > 0 && x + w <= 1 + 1e-9 && y + h <= 1 + 1e-9);
}

export function FinancialSourcePage({ source, expanded = false, zoom = 1 }: { source: FinancialReportSource; expanded?: boolean; zoom?: number }) {
  const [imageFailed, setImageFailed] = useState(false);
  const [pageRatio, setPageRatio] = useState(1 / Math.SQRT2);
  if (!source.png_base64?.startsWith("iVBORw0KGgo") || imageFailed) {
    return <p role="status">Trang {source.page}: chưa mở được ảnh trang. Bạn có thể mở bản PDF bên dưới.</p>;
  }
  const context = validBoxes(source.context_boxes);
  const evidence = validBoxes(source.boxes);
  return (
    <figure className="financial-source-figure" style={expanded ? {
      width: `calc(min(1000px, calc(100vw - var(--financial-viewer-inline-space, 112px)), calc((100dvh - 230px) * ${pageRatio})) * ${zoom})`,
    } : undefined}>
      <div className="financial-source-page">
        <img src={`data:image/png;base64,${source.png_base64}`} alt={`Trang ${source.page} của báo cáo tài chính`} onError={() => setImageFailed(true)} onLoad={(event) => {
          const { naturalWidth, naturalHeight } = event.currentTarget;
          if (naturalWidth > 0 && naturalHeight > 0) setPageRatio(naturalWidth / naturalHeight);
        }} />
        {(context.length > 0 || evidence.length > 0) && (
          <svg viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
            {context.map((box, index) => <rect key={`context-${index}`} className="financial-source-context" x={box.x} y={box.y} width={box.w} height={box.h} vectorEffect="non-scaling-stroke" />)}
            {evidence.map((box, index) => <rect key={`evidence-${index}`} className="financial-source-evidence" x={box.x} y={box.y} width={box.w} height={box.h} vectorEffect="non-scaling-stroke" />)}
          </svg>
        )}
      </div>
      <figcaption>
        Trang {source.page} · {evidence.length > 0 ? "Khung vàng đánh dấu vị trí trích dẫn." : "Chỉ xác định được trang; chưa có vùng trích dẫn chính xác."}
        {context.length > 0 && " Khung xanh đánh dấu ngữ cảnh."}
      </figcaption>
    </figure>
  );
}

function FinancialSourceDetail({ turnId, citation, context, expanded, onExpand, onCollapse }: {
  turnId: string;
  citation: FinancialReportCitation;
  context: FinancialSourceContext;
  expanded: boolean;
  onExpand: () => void;
  onCollapse: () => void;
}) {
  const { conversationId, revision } = context;
  const [source, setSource] = useState<FinancialReportSource>();
  const [sourceError, setSourceError] = useState("");
  const sourceLoad = useRef<{ key: string; result: Promise<FinancialReportSource> } | null>(null);
  const [wantPdf, setWantPdf] = useState(false);
  const [pdfUrl, setPdfUrl] = useState("");
  const [pdfError, setPdfError] = useState("");
  const [zoom, setZoom] = useState(1);
  const expandRef = useRef<HTMLButtonElement>(null);
  const collapseRef = useRef<HTMLButtonElement>(null);
  const wasExpanded = useRef(false);

  useEffect(() => {
    if (expanded) {
      setZoom(1);
      collapseRef.current?.focus();
    } else if (wasExpanded.current) {
      expandRef.current?.focus();
    }
    wasExpanded.current = expanded;
  }, [expanded]);

  useEffect(() => {
    // React's development mount check repeats this effect. The first request
    // may already be running on the worker even if its fetch is aborted.
    const key = `${conversationId}:${turnId}:${revision}:${citation.source_id}`;
    if (sourceLoad.current?.key !== key) {
      sourceLoad.current = { key, result: financialReportsApi.source(turnId, citation.source_id, undefined, { conversationId, revision }) };
    }
    let visible = true;
    void sourceLoad.current.result.then((value) => {
      if (visible) setSource(value);
    }).catch((error: unknown) => {
      if (visible) setSourceError(financialSourceErrorMessage(error, "preview"));
    });
    return () => { visible = false; };
  }, [conversationId, turnId, revision, citation.source_id]);

  useEffect(() => {
    if (!wantPdf) return;
    const controller = new AbortController();
    let url: string | undefined;
    void financialReportsApi.pdf(turnId, controller.signal, { conversationId, revision }).then((blob) => {
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(blob);
      setPdfUrl(url);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setPdfError(financialSourceErrorMessage(error, "pdf"));
    });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [conversationId, turnId, revision, wantPdf]);

  const page = source?.page ?? citation.page;
  return (
    <div className={`financial-source-detail${expanded ? " financial-source-detail-expanded" : ""}`}>
      {expanded ? (
        <div className="financial-source-toolbar" aria-label="Thu phóng nguồn PDF">
          <span>{sourceLabel(citation)}</span>
          <div className="financial-source-zoom-controls">
            <button type="button" className="chat-history-button" aria-label="Thu nhỏ ảnh" disabled={zoom <= 1} onClick={() => setZoom(value => Math.max(1, value - 0.25))}><Minus size={16} aria-hidden="true" /></button>
            <span className="financial-source-zoom-value" title="Tỷ lệ so với chế độ vừa trang">{Math.round(zoom * 100)}%</span>
            <button type="button" className="chat-history-button" aria-label="Phóng to ảnh" disabled={zoom >= 3} onClick={() => setZoom(value => Math.min(3, value + 0.25))}><Plus size={16} aria-hidden="true" /></button>
            <button type="button" className="chat-history-button" onClick={() => setZoom(1)}>Vừa trang</button>
            <button ref={collapseRef} type="button" className="chat-history-button" onClick={onCollapse}><Minimize2 size={16} aria-hidden="true" /> Thu về khung bên</button>
          </div>
        </div>
      ) : (
        <>
          <strong>{sourceLabel(citation)}</strong>
          {citation.claim_text && <p><strong>Nhận định:</strong> {citation.claim_text}</p>}
          {citation.quote && <blockquote>{citation.quote}</blockquote>}
        </>
      )}
      <div className={expanded ? "financial-source-viewport" : undefined}>
        {source ? <FinancialSourcePage source={source} expanded={expanded} zoom={zoom} /> : sourceError ? <p role="alert">{sourceError}</p> : <p role="status">Đang mở trang PDF…</p>}
      </div>
      {!expanded && source?.png_base64?.startsWith("iVBORw0KGgo") && (
        <button ref={expandRef} type="button" className="chat-history-button financial-source-expand" onClick={onExpand}><Maximize2 size={16} aria-hidden="true" /> Phóng to nguồn</button>
      )}
      {!expanded && (pdfUrl ? (
        <a href={`${pdfUrl}${page && Number.isInteger(page) && page > 0 ? `#page=${page}` : ""}`} target="_blank" rel="noreferrer">Mở PDF đầy đủ trong thẻ mới</a>
      ) : pdfError ? (
        <p role="alert">{pdfError}</p>
      ) : (
        <button type="button" className="chat-history-button" disabled={wantPdf} onClick={() => setWantPdf(true)}>{wantPdf ? "Đang tải PDF…" : "Tải bản PDF đầy đủ"}</button>
      ))}
    </div>
  );
}

export function FinancialReportResult({
  result,
  conversationId,
  reportTitle,
  pending = false,
  disabled = false,
  onReply,
  retry,
}: {
  result: FinancialReportTurn;
  conversationId: string;
  reportTitle?: string;
  pending?: boolean;
  disabled?: boolean;
  onReply: FinancialReply;
  retry?: FinancialRetry;
}) {
  return <FinancialReportGroup results={[result]} conversationId={conversationId} reportTitle={reportTitle}
    status={result.status} pending={pending} disabled={disabled} onReply={onReply} retryFor={() => retry} />;
}

export function FinancialReportGroup({
  results, conversationId, reportTitle, reportTitleFor, reportPeriodFor, status,
  statusTitle, pending = false, disabled = false, onReply, retryFor, notices, conclusion, summarizedOperands, relatedSources,
}: {
  results: FinancialReportTurn[];
  conversationId: string;
  reportTitle?: string;
  reportTitleFor?: (result: FinancialReportTurn) => string | undefined;
  reportPeriodFor?: (result: FinancialReportTurn) => string | undefined;
  status: FinancialReportTurn["status"];
  statusTitle?: string;
  pending?: boolean;
  disabled?: boolean;
  onReply: FinancialReply;
  retryFor?: (result: FinancialReportTurn) => FinancialRetry | undefined;
  notices?: ReactNode;
  conclusion?: ReactNode;
  summarizedOperands?: ReadonlyMap<FinancialReportTurn, string>;
  relatedSources?: FinancialSourceSelection[];
}) {
  const [selection, setSelection] = useState<FinancialSourceSelection | null>(null);
  const [expanded, setExpanded] = useState(false);
  function openSource(result: FinancialReportTurn, citation: FinancialReportCitation) {
    setExpanded(false);
    const fact = verifiedFactWithSource(result);
    setSelection({
      result,
      citation: fact?.source_id === citation.source_id && !citation.metric
        ? { ...citation, metric: fact.metric }
        : citation,
    });
  }
  function closeSource() {
    if (expanded) setExpanded(false);
    else setSelection(null);
  }
  const shownAnswers = new Set<string>();
  const shownReports = new Set<string>();
  const verifiedSources = new Map<string, NumberedSource>();
  for (const result of results) {
    for (const citation of result.citations) {
      const key = citationIdentity(result, citation.source_id);
      if (!verifiedSources.has(key)) {
        verifiedSources.set(key, { result, citation, number: verifiedSources.size + 1 });
      }
    }
  }
  const sourceGroups = groupVerifiedCitations([...verifiedSources.values()]);
  const multipleReports = new Set(results.filter((item) => item.citations.length > 0).map(sourceDocumentKey)).size > 1;
  const candidates = (relatedSources ?? relatedFinancialSources(results)).slice(0, 3);
  const candidatesByPage = new Map<string, FinancialSourceSelection[]>();
  for (const entry of candidates) {
    const key = JSON.stringify([sourceDocumentKey(entry.result), entry.citation.page]);
    const entries = candidatesByPage.get(key) ?? [];
    entries.push(entry);
    candidatesByPage.set(key, entries);
  }

  function citationLink({ result, citation, number }: NumberedSource, label: string) {
    return <button type="button" className="chat-history-button" aria-haspopup="dialog" onClick={() => openSource(result, citation)}>
      <FileText size={15} aria-hidden="true" /> <span className="financial-source-number">[{number}]</span> {label}
    </button>;
  }

  function answerParagraphs(result: FinancialReportTurn) {
    const paragraphs = publicReportAnswer(result).trim().split(/\n\s*\n/);
    const context = result.request_context;
    const reviewedPoints = context?.answer_path === "verified_passage_synthesis" ? context.summary_point_sources : undefined;
    const missingParagraph = result.coverage?.unverified_requested_parts?.length ? 1 : 0;
    const usePointSources = reviewedPoints?.length === paragraphs.length - missingParagraph;
    return paragraphs.map((paragraph, index) => {
      const sourceIds = usePointSources ? reviewedPoints?.[index] ?? []
        : result.status === "draft" && index === paragraphs.length - 1
          ? result.citations.map((citation) => citation.source_id) : [];
      const numbers = [...new Set(sourceIds.flatMap((sourceId) => {
        const source = verifiedSources.get(citationIdentity(result, sourceId));
        return source ? [source.number] : [];
      }))].sort((left, right) => left - right);
      return <p key={index}>{paragraph}{numbers.length > 0 && (
        <sup className="financial-source-number" aria-label={`Nguồn PDF ${numbers.join(", ")}`}> [{numbers.join(", ")}]</sup>
      )}</p>;
    });
  }

  const sourceChecked = status === "draft" && results.length > 0 && results.every(
    (result) => result.status === "draft" && result.ai_processing?.answer === "gemini",
  );
  return (
    <section className={`chat-answer financial-report-exchange${results.length > 1 ? " financial-report-group" : ""}`} aria-label="Kết quả báo cáo tài chính">
      {reportTitle && <p className="muted"><strong>Báo cáo đã chọn:</strong> {reportTitle}</p>}
      <p className="financial-report-status">{statusTitle ?? (sourceChecked ? "Đã đối chiếu nguồn PDF" : STATUS_LABELS[status])}</p>
      {notices}
      {conclusion}
      {results.map((result) => {
        const answer = result.answer.trim();
        const answerKey = JSON.stringify([result.document_id ?? result.turn_id, answer]);
        const showAnswer = answer && !summarizedOperands?.has(result) && !shownAnswers.has(answerKey);
        if (showAnswer) shownAnswers.add(answerKey);
        const clarify = pending && result.status === "clarify";
        const verifiedFact = verifiedFactWithSource(result);
        const retry = result.status === "temporarily_unavailable" ? retryFor?.(result) : undefined;
        const documentId = result.document_id;
        const sourceTitle = !reportTitle && documentId && !shownReports.has(documentId)
          ? result.report_title || reportTitleFor?.(result) : undefined;
        if (sourceTitle && documentId) shownReports.add(documentId);
        if (!showAnswer && !clarify && !retry && !verifiedFact && !sourceTitle) return null;
        return <div className="financial-report-item" key={`${result.turn_id}:${result.revision}`}>
          {sourceTitle && <p className="muted"><strong>Báo cáo đã chọn:</strong> {sourceTitle}</p>}
          {showAnswer && <div className="financial-report-answer" aria-live={clarify || result.status === "temporarily_unavailable" ? "polite" : undefined}>{answerParagraphs(result)}</div>}
          {verifiedFact && <FinancialFactEvidence fact={verifiedFact} />}
          {clarify && <FinancialClarificationForm result={result} disabled={disabled} onReply={onReply} />}
          {retry && <button className="chat-history-button" type="button" disabled={disabled} onClick={retry.submit}>{retry.label}</button>}
        </div>;
      })}
      {sourceGroups.length > 0 && <section className="financial-report-sources" aria-label="Nguồn đối chiếu từ PDF">
        <h3>Nguồn đối chiếu từ PDF</h3>
        <ul className="financial-report-citations" aria-label="Trích dẫn PDF">
          {sourceGroups.map((group) => {
            const [entry] = group;
            const { result, citation } = entry;
            const fact = verifiedFactWithSource(result);
            const metric = fact?.source_id === citation.source_id ? fact.metric : citation.metric ?? summarizedOperands?.get(result);
            const title = multipleReports ? result.report_title || reportTitleFor?.(result) : undefined;
            const reportSuffix = title ? ` · ${title}` : "";
            return <li key={entry.number}>{group.length === 1
              ? citationLink(entry, citationButtonLabel(citation, metric) + reportSuffix)
              : <details className="financial-citation-page">
                <summary>Trang {citation.page} · {group.length} đoạn trích{reportSuffix}</summary>
                <ul className="financial-report-citations" aria-label={`Trích dẫn trang ${citation.page}`}>
                  {group.map((source, index) => (
                    <li key={source.number}>{citationLink(source, `Mở nguồn PDF · Đoạn ${index + 1}`)}</li>
                  ))}
                </ul>
              </details>}</li>;
          })}
        </ul>
      </section>}
      {candidates.length > 0 && (
        <details className="financial-related-excerpts">
          <summary>Đoạn tham khảo trong PDF ({candidates.length})</summary>
          <p className="muted">Các đoạn sau giúp đọc thêm về câu hỏi. Phần còn thiếu vẫn chưa có căn cứ xác nhận.</p>
          <ul className="financial-report-citations" aria-label="Các đoạn tham khảo">
            {[...candidatesByPage].map(([key, entries]) => {
              const { result, citation } = entries[0]!;
              const title = result.report_title || reportTitleFor?.(result) || reportTitle;
              const period = result.report_period || reportPeriodFor?.(result);
              return <li key={key} className="financial-related-page">
                <p className="muted">{reportContextLabel(title, period, citation)}</p>
                <ul className="financial-report-citations">
                  {entries.map(({ result: item, citation: excerpt }) => (
                    <li key={sourceIdentity(item, excerpt)} className="financial-related-excerpt">
                      <blockquote>{excerpt.quote}</blockquote>
                      {item.candidate_pdf_available && <button type="button" className="chat-history-button" aria-haspopup="dialog" onClick={() => openSource(item, excerpt)}>
                        <FileText size={15} aria-hidden="true" /> Xem đoạn và PDF
                      </button>}
                    </li>
                  ))}
                </ul>
              </li>;
            })}
          </ul>
        </details>
      )}
      <AccessibleDialog open={Boolean(selection)} onClose={closeSource} title="Nguồn trên báo cáo PDF" variant="drawer" className={`financial-source-drawer${expanded ? " financial-source-expanded" : ""}`}>
        {selection && <FinancialSourceDetail
          key={`${conversationId}:${selection.result.turn_id}:${selection.result.revision}:${selection.citation.source_id}`}
          turnId={selection.result.turn_id}
          citation={selection.citation}
          context={{ conversationId, revision: selection.result.revision }}
          expanded={expanded}
          onExpand={() => setExpanded(true)}
          onCollapse={() => setExpanded(false)}
        />}
      </AccessibleDialog>
    </section>
  );
}

function FinancialClarificationForm({ result, disabled, onReply }: {
  result: FinancialReportTurn;
  disabled: boolean;
  onReply: (text: string, followup: FinancialFollowup) => void;
}) {
  const inputId = useId();
  const [draft, setDraft] = useState("");
  const followup = { turn_id: result.turn_id, revision: result.revision };

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (text && !disabled) onReply(text, followup);
  }

  return (
    <form className="financial-clarification" onSubmit={submit}>
      {result.options.length > 0 && (
        <div className="financial-action-row" role="group" aria-label="Lựa chọn làm rõ">
          {result.options.map((option) => (
            <button key={option.id} className="chat-history-button" type="button" disabled={disabled} onClick={() => onReply(option.label, { ...followup, option_id: option.id })}>
              {option.label}
            </button>
          ))}
        </div>
      )}
      <label htmlFor={inputId}>Thông tin làm rõ</label>
      <div className="financial-clarification-input">
        <input
          id={inputId}
          type="text"
          autoComplete="off"
          enterKeyHint="send"
          placeholder="Nhập câu trả lời của bạn…"
          maxLength={1500}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          disabled={disabled}
        />
        <button type="submit" className="chat-history-button" disabled={disabled || !draft.trim()}><Send size={15} aria-hidden="true" /> Gửi làm rõ</button>
      </div>
    </form>
  );
}
