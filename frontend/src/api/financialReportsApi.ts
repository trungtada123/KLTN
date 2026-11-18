import { apiBase } from "./apiBase";
import { conversationKeyHeader } from "./conversationApi";

export type FinancialReportDocument = {
  document_id: string | null;
  sha256: string;
  title: string;
  ticker: string | null;
  company_name?: string | null;
  period: string | null;
  period_end?: string | null;
  catalog_scope?: "separate" | "consolidated" | "combined" | null;
  catalog_current?: boolean;
  provenance: "research_bundle" | "ssc" | "hnx" | "cafef";
  status: "ready" | "pending_parse";
};

export type FinancialReportCatalog = {
  enabled: boolean;
  unified_chat_enabled?: boolean;
  documents: FinancialReportDocument[];
  worker_startup?: "cold" | "warming" | "ready" | "unavailable";
};
export type FinancialReportOption = { id: string; label: string };
export type FinancialReportCitation = {
  source_id: string;
  quote: string;
  page: number | null;
  metric?: string | null;
  claim_text?: string | null;
  table_id?: string | null;
  row?: number | string | null;
  col?: number | string | null;
};
export type FinancialVerifiedFact = {
  company: string;
  metric: string;
  date: string;
  amount: string;
  unit: string;
  scope: string | null;
  statement: string | null;
  source_id: string;
};
export type FinancialReportTurn = {
  turn_id: string;
  document_id: string | null;
  report_title?: string;
  report_period?: string;
  status: "clarify" | "draft" | "partial" | "insufficient_evidence" | "review_required" | "temporarily_unavailable";
  ai_processing?: {
    interpretation?: "gemini";
    answer?: "gemini" | "report_worker" | null;
    pdf_passages?: number;
  };
  coverage?: { verified_parts: number; unverified_requested_parts: string[] };
  request_context?: { answer_path?: string; summary_point_sources?: string[][] };
  clarification_kind?: "report_selection" | "ai_report_dialogue";
  revision: number;
  answer: string;
  options: FinancialReportOption[];
  citations: FinancialReportCitation[];
  verified_fact?: FinancialVerifiedFact;
  publication_validation?: { valid: boolean; source_id?: string };
  candidate_sources?: FinancialReportCitation[];
  candidate_pdf_available?: boolean;
  retry_followup?: FinancialFollowup;
  restart_from_turn_id?: string;
};
export type FinancialClarification = { option_id: string; text?: never } | { text: string; option_id?: never };
export type FinancialFollowup = { turn_id: string; revision: number; option_id?: string };
export type FinancialSourceContext = { conversationId: string; revision: number };
export type FinancialSourceBox = { x: number; y: number; w: number; h: number };
export type FinancialReportSource = {
  page: number;
  boxes: FinancialSourceBox[];
  context_boxes: FinancialSourceBox[];
  png_base64: string | null;
};

const DOCUMENT_ROUTING_ERRORS: Partial<Record<string, string>> = {
  FINANCIAL_REPORT_DOCUMENT_CHOICE_REQUIRED: "Bạn muốn hỏi về công ty nào? Hãy thêm tên hoặc mã công ty vào câu hỏi rồi gửi lại.",
  FINANCIAL_REPORT_COMPANY_NOT_REGISTERED: "Chưa có báo cáo của doanh nghiệp này. Bạn có thể hỏi về doanh nghiệp khác.",
  FINANCIAL_REPORT_EDITION_NOT_AVAILABLE: "Chưa có báo cáo đúng kỳ hoặc phạm vi đã hỏi. Bạn có thể hỏi về kỳ hoặc phạm vi khác.",
  FINANCIAL_REPORT_MULTI_COMPANY: "Vui lòng hỏi về một doanh nghiệp mỗi lượt.",
};

export class FinancialReportsError extends Error {
  constructor(public readonly status: number, public readonly code?: string) {
    super((code && DOCUMENT_ROUTING_ERRORS[code]) || (code === "FINANCIAL_REPORT_WORKER_WARMING"
      ? "Báo cáo tài chính đang khởi động. Bạn có thể dùng chat thường trong lúc chờ."
      : status === 409 || status === 410
      ? "Yêu cầu làm rõ đã thay đổi hoặc hết hạn. Hãy đặt lại câu hỏi."
      : status === 404
        ? "Không tìm thấy báo cáo, phiên hỏi đáp hoặc nguồn đã chọn."
        : status === 429
          ? "Dịch vụ báo cáo đang bận. Hãy thử lại sau."
          : "Chưa thể kết nối dịch vụ báo cáo tài chính. Hãy thử lại."));
  }

  get needsReportChoice() {
    return this.code !== undefined && Object.hasOwn(DOCUMENT_ROUTING_ERRORS, this.code);
  }
}

async function request(path: string, signal?: AbortSignal, body?: object): Promise<Response> {
  const response = await fetch(`${apiBase}/financial-reports${path}`, {
    method: body === undefined ? "GET" : "POST",
    credentials: "include",
    headers: { ...conversationKeyHeader(), ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: unknown } | null;
    throw new FinancialReportsError(response.status, typeof body?.detail === "string" ? body.detail : undefined);
  }
  return response;
}

const questionPath = (turnId: string) => `/questions/${encodeURIComponent(turnId)}`;

function sourceQuery(context?: FinancialSourceContext) {
  return context ? `?${new URLSearchParams({ conversation_id: context.conversationId, revision: String(context.revision) })}` : "";
}

export const financialReportsApi = {
  async catalog(signal?: AbortSignal): Promise<FinancialReportCatalog> {
    return (await request("", signal)).json();
  },
  async ask(question: string, previousTurnId?: string, signal?: AbortSignal): Promise<FinancialReportTurn> {
    return (await request("/questions", signal, {
      question, ...(previousTurnId ? { previous_turn_id: previousTurnId } : {}),
    })).json();
  },
  async clarify(turnId: string, revision: number, choice: FinancialClarification, signal?: AbortSignal): Promise<FinancialReportTurn> {
    return (await request(`${questionPath(turnId)}/clarify`, signal, { revision, ...choice })).json();
  },
  async source(turnId: string, sourceId: string, signal?: AbortSignal, context?: FinancialSourceContext): Promise<FinancialReportSource> {
    return (await request(`${questionPath(turnId)}/sources/${encodeURIComponent(sourceId)}${sourceQuery(context)}`, signal)).json();
  },
  async pdf(turnId: string, signal?: AbortSignal, context?: FinancialSourceContext): Promise<Blob> {
    const response = await request(`${questionPath(turnId)}/pdf${sourceQuery(context)}`, signal);
    if (response.headers.get("Content-Type")?.split(";", 1)[0]?.trim().toLowerCase() !== "application/pdf") {
      throw new Error("Phản hồi nguồn không phải là tệp PDF.");
    }
    return response.blob();
  },
};
