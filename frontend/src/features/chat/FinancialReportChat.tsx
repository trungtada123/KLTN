import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { FileText, Send } from "lucide-react";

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

function validBoxes(boxes: FinancialSourceBox[]) {
  return boxes.slice(0, 256).filter(({ x, y, w, h }) => [x, y, w, h].every(Number.isFinite)
    && x >= 0 && y >= 0 && w > 0 && h > 0 && x + w <= 1 + 1e-9 && y + h <= 1 + 1e-9);
}

export function FinancialSourcePage({ source }: { source: FinancialReportSource }) {
  const [imageFailed, setImageFailed] = useState(false);
  if (!source.png_base64?.startsWith("iVBORw0KGgo") || imageFailed) {
    return <p role="status">Trang {source.page}: chưa mở được ảnh trang. Bạn có thể mở bản PDF bên dưới.</p>;
  }
  const context = validBoxes(source.context_boxes);
  const evidence = validBoxes(source.boxes);
  return (
    <figure className="financial-source-figure">
      <div className="financial-source-page">
        <img src={`data:image/png;base64,${source.png_base64}`} alt={`Trang ${source.page} của báo cáo tài chính`} onError={() => setImageFailed(true)} />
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

function FinancialSourceDetail({ turnId, citation, context }: { turnId: string; citation: FinancialReportCitation; context: FinancialSourceContext }) {
  const { conversationId, revision } = context;
  const [source, setSource] = useState<FinancialReportSource>();
  const [sourceError, setSourceError] = useState("");
  const sourceLoad = useRef<{ key: string; result: Promise<FinancialReportSource> } | null>(null);
  const [wantPdf, setWantPdf] = useState(false);
  const [pdfUrl, setPdfUrl] = useState("");
  const [pdfError, setPdfError] = useState("");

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
    <div className="financial-source-detail">
      <strong>{sourceLabel(citation)}</strong>
      {citation.claim_text && <p><strong>Nhận định:</strong> {citation.claim_text}</p>}
      {citation.quote && <blockquote>{citation.quote}</blockquote>}
      {source ? <FinancialSourcePage source={source} /> : sourceError ? <p role="alert">{sourceError}</p> : <p role="status">Đang mở trang PDF…</p>}
      {pdfUrl ? (
        <a href={`${pdfUrl}${page && Number.isInteger(page) && page > 0 ? `#page=${page}` : ""}`} target="_blank" rel="noreferrer">Mở PDF đầy đủ trong thẻ mới</a>
      ) : pdfError ? (
        <p role="alert">{pdfError}</p>
      ) : (
        <button type="button" className="chat-history-button" disabled={wantPdf} onClick={() => setWantPdf(true)}>{wantPdf ? "Đang tải PDF…" : "Tải bản PDF đầy đủ"}</button>
      )}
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
  onReply: (text: string, followup: FinancialFollowup) => void;
  retry?: { label: string; submit: () => void };
}) {
  const [selection, setSelection] = useState<FinancialReportCitation | null>(null);
  return (
    <section className="chat-answer financial-report-exchange" aria-label="Kết quả báo cáo tài chính">
      {reportTitle && <p className="muted"><strong>Báo cáo đã chọn:</strong> {reportTitle}</p>}
      <FinancialReportAnswer result={result} pending={pending} />
      {pending && (
        <FinancialClarificationForm result={result} disabled={disabled} onReply={onReply} />
      )}
      {result.status === "temporarily_unavailable" && retry && (
        <button className="chat-history-button" type="button" disabled={disabled} onClick={retry.submit}>{retry.label}</button>
      )}
      {result.citations.length > 0 && (
        <ul className="financial-report-citations" aria-label="Trích dẫn PDF">
          {result.citations.map((citation, index) => (
            <li key={`${citation.source_id}-${index}`}>
              <button type="button" className="chat-history-button" aria-haspopup="dialog" onClick={() => setSelection(citation)}>
                <FileText size={15} /> {sourceLabel(citation)} · Mở nguồn PDF
              </button>
            </li>
          ))}
        </ul>
      )}
      {!!result.candidate_sources?.length && (
        <details>
          <summary>Các đoạn liên quan cần đối chiếu ({result.candidate_sources.length})</summary>
          <p className="muted">Đây là các đoạn truy xuất từ PDF, chưa xác nhận hỗ trợ câu trả lời. Bạn có thể mở từng đoạn để đối chiếu.</p>
          <ul className="financial-report-citations" aria-label="Các đoạn liên quan">
            {result.candidate_sources.map((candidate) => (
              <li key={candidate.source_id}>
                {result.candidate_pdf_available ? (
                  <button type="button" className="chat-history-button" aria-haspopup="dialog" onClick={() => setSelection(candidate)}>
                    <FileText size={15} /> {sourceLabel(candidate)} · Xem đoạn và PDF
                  </button>
                ) : <details><summary>{sourceLabel(candidate)}</summary><p>{candidate.quote}</p></details>}
              </li>
            ))}
          </ul>
        </details>
      )}
      <AccessibleDialog open={Boolean(selection)} onClose={() => setSelection(null)} title="Nguồn trên báo cáo PDF" variant="drawer" className="financial-source-drawer">
        {selection && <FinancialSourceDetail
          key={`${conversationId}:${result.turn_id}:${result.revision}:${selection.source_id}`}
          turnId={result.turn_id}
          citation={selection}
          context={{ conversationId, revision: result.revision }}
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
