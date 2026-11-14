import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { FileText, Maximize2, Minimize2, Minus, Plus, Send } from "lucide-react";

import {
  financialReportsApi,
  type FinancialFollowup,
  type FinancialReportCitation,
  type FinancialReportSource,
  type FinancialReportTurn,
  type FinancialSourceBox,
  type FinancialSourceContext,
} from "../../api/financialReportsApi";
import { AccessibleDialog } from "../../components/AccessibleDialog";

const STATUS_LABELS: Record<FinancialReportTurn["status"], string> = {
  clarify: "Cần làm rõ",
  draft: "Bản nháp · Cần người kiểm tra",
  partial: "Trả lời được một phần · Cần đối chiếu nguồn",
  insufficient_evidence: "Chưa đủ bằng chứng",
  review_required: "Cần người kiểm tra nguồn",
  temporarily_unavailable: "Tạm thời chưa xử lý được",
};

type FinancialRetry = { label: string; submit: () => void };
type FinancialReply = (text: string, followup: FinancialFollowup) => void;
type FinancialSourceSelection = {
  result: FinancialReportTurn;
  citation: FinancialReportCitation;
};

export function FinancialReportAnswer({ result, pending }: { result: FinancialReportTurn; pending?: boolean }) {
  return (
    <>
      <p className="financial-report-status">{STATUS_LABELS[result.status]}</p>
      <div className="financial-report-answer" aria-live={pending || result.status === "temporarily_unavailable" ? "polite" : undefined}>{result.answer}</div>
    </>
  );
}

function sourceLabel(citation: FinancialReportCitation) {
  return [
    citation.page ? `Trang ${citation.page}` : "Chưa xác định trang",
    citation.table_id ? `Bảng ${citation.table_id}` : null,
    citation.row != null ? `Dòng ${citation.row}` : null,
    citation.col != null ? `Cột ${citation.col}` : null,
  ].filter(Boolean).join(" · ");
}

function citationButtonLabel(citation: FinancialReportCitation) {
  return [
    "Mở nguồn PDF",
    citation.page ? `Trang ${citation.page}` : null,
    citation.col != null ? `Cột ${citation.col}` : null,
  ].filter(Boolean).join(" · ");
}

type CitationGroup = [FinancialReportCitation, ...FinancialReportCitation[]];

function groupVerifiedCitations(citations: FinancialReportCitation[]): CitationGroup[] {
  const groups: CitationGroup[] = [];
  const narrativePages = new Map<number, CitationGroup>();
  const seenSources = new Set<string>();
  for (const citation of citations) {
    if (seenSources.has(citation.source_id)) continue;
    seenSources.add(citation.source_id);
    if (!citation.page || citation.table_id || citation.row != null || citation.col != null) {
      groups.push([citation]);
      continue;
    }
    const pageGroup = narrativePages.get(citation.page);
    if (pageGroup) {
      pageGroup.push(citation);
    } else {
      const first: CitationGroup = [citation];
      narrativePages.set(citation.page, first);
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
    }).catch(() => {
      if (visible) setSourceError("Chưa mở được ảnh trang và vị trí trích dẫn.");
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
    }).catch(() => {
      if (!controller.signal.aborted) setPdfError("Chưa mở được bản PDF đầy đủ.");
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
  results, conversationId, reportTitle, reportTitleFor, status, pending = false, disabled = false, onReply, retryFor,
  notices, conclusion,
}: {
  results: FinancialReportTurn[];
  conversationId: string;
  reportTitle?: string;
  reportTitleFor?: (result: FinancialReportTurn) => string | undefined;
  status: FinancialReportTurn["status"];
  pending?: boolean;
  disabled?: boolean;
  onReply: FinancialReply;
  retryFor?: (result: FinancialReportTurn) => FinancialRetry | undefined;
  notices?: ReactNode;
  conclusion?: ReactNode;
}) {
  const [selection, setSelection] = useState<FinancialSourceSelection | null>(null);
  const [expanded, setExpanded] = useState(false);
  function openSource(result: FinancialReportTurn, citation: FinancialReportCitation) {
    setExpanded(false);
    setSelection({ result, citation });
  }
  function closeSource() {
    if (expanded) setExpanded(false);
    else setSelection(null);
  }
  const shownAnswers = new Set<string>();
  const shownReports = new Set<string>();
  const candidatesByPage = new Map<string, Map<string, FinancialSourceSelection>>();
  for (const result of results) {
    for (const citation of result.candidate_sources ?? []) {
      const pageKey = JSON.stringify([result.document_id ?? result.turn_id, citation.page]);
      const candidates = candidatesByPage.get(pageKey) ?? new Map();
      const key = JSON.stringify([citation.source_id, citation.quote]);
      const previous = candidates.get(key);
      if (!previous || (!previous.result.candidate_pdf_available && result.candidate_pdf_available)) {
        candidates.set(key, { result, citation });
      }
      candidatesByPage.set(pageKey, candidates);
    }
  }
  const candidateCount = Array.from(candidatesByPage.values()).reduce((total, page) => total + page.size, 0);

  function candidateLink({ result, citation }: FinancialSourceSelection, label: string) {
    return result.candidate_pdf_available ? (
      <button type="button" className="chat-history-button" aria-haspopup="dialog" onClick={() => openSource(result, citation)}>
        <FileText size={15} /> {label} · Xem đoạn và PDF
      </button>
    ) : <details><summary>{label}</summary><p>{citation.quote}</p></details>;
  }

  function citationLink(result: FinancialReportTurn, citation: FinancialReportCitation, label: string) {
    return <button type="button" className="chat-history-button" aria-haspopup="dialog" onClick={() => openSource(result, citation)}>
      <FileText size={15} aria-hidden="true" /> {label}
    </button>;
  }

  return (
    <section className={`chat-answer financial-report-exchange${results.length > 1 ? " financial-report-group" : ""}`} aria-label="Kết quả báo cáo tài chính">
      {reportTitle && <p className="muted"><strong>Báo cáo đã chọn:</strong> {reportTitle}</p>}
      <p className="financial-report-status">{STATUS_LABELS[status]}</p>
      {notices}
      {results.map((result) => {
        const answer = result.answer.trim();
        const answerKey = JSON.stringify([result.document_id ?? result.turn_id, answer]);
        const showAnswer = answer && !shownAnswers.has(answerKey);
        if (showAnswer) shownAnswers.add(answerKey);
        const clarify = pending && result.status === "clarify";
        const retry = result.status === "temporarily_unavailable" ? retryFor?.(result) : undefined;
        const documentId = result.document_id;
        const sourceTitle = documentId && !shownReports.has(documentId) ? reportTitleFor?.(result) : undefined;
        if (sourceTitle && documentId) shownReports.add(documentId);
        if (!showAnswer && !clarify && !retry && !result.citations.length && !sourceTitle) return null;
        return <div className="financial-report-item" key={`${result.turn_id}:${result.revision}`}>
          {sourceTitle && <p className="muted"><strong>Báo cáo đã chọn:</strong> {sourceTitle}</p>}
          {showAnswer && <div className="financial-report-answer" aria-live={clarify || result.status === "temporarily_unavailable" ? "polite" : undefined}>{result.answer}</div>}
          {clarify && <FinancialClarificationForm result={result} disabled={disabled} onReply={onReply} />}
          {retry && <button className="chat-history-button" type="button" disabled={disabled} onClick={retry.submit}>{retry.label}</button>}
          {result.citations.length > 0 && <ul className="financial-report-citations" aria-label="Trích dẫn PDF">
            {groupVerifiedCitations(result.citations).map((group) => {
              const [first] = group;
              return <li key={first.source_id}>{group.length === 1 ? citationLink(result, first, citationButtonLabel(first)) : (
                <details className="financial-citation-page">
                  <summary>Trang {first.page} · {group.length} đoạn trích</summary>
                  <ul className="financial-report-citations" aria-label={`Trích dẫn trang ${first.page}`}>
                    {group.map((citation, index) => (
                      <li key={citation.source_id}>{citationLink(result, citation, `Mở nguồn PDF · Đoạn ${index + 1}`)}</li>
                    ))}
                  </ul>
                </details>
              )}</li>;
            })}
          </ul>}
        </div>;
      })}
      {conclusion}
      {candidateCount > 0 && (
        <details>
          <summary>Đoạn PDF cần đối chiếu ({candidateCount})</summary>
          <p className="muted">Các đoạn này chưa được xác nhận là nguồn cho câu trả lời.</p>
          <ul className="financial-report-citations" aria-label="Các đoạn liên quan">
            {[...candidatesByPage].map(([key, candidates]) => {
              const entries = [...candidates.values()];
              const first = entries[0];
              if (!first) return null;
              return <li key={key}>{entries.length === 1 ? candidateLink(first, sourceLabel(first.citation)) : (
                <details>
                  <summary>{sourceLabel(first.citation)} · {entries.length} đoạn</summary>
                  <ul className="financial-report-citations" aria-label="Đoạn trên trang">
                    {[...candidates].map(([id, entry], index) => <li key={id}>{candidateLink(entry, `Đoạn ${index + 1}`)}</li>)}
                  </ul>
                </details>
              )}</li>;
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
