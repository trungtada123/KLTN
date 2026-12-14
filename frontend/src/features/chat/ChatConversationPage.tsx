import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowRight,
  BarChart2,
  CheckCircle2,
  ChevronDown,
  CircleDot,
  CircleStop,
  Clock3,
  FileText,
  History,
  Layers,
  LoaderCircle,
  PieChart,
  Plus,
  RefreshCw,
  Send,
  Sparkles,
  Trash2,
  TrendingUp,
  TriangleAlert,
  UserRound,
  XCircle,
} from "lucide-react";
import { Link, useLocation, useNavigate } from "react-router";

import { AccessibleDialog } from "../../components/AccessibleDialog";
import { AstroFiLogo } from "../../components/AstroFiLogo";
import { conversationApi, conversationBrowserOwnerVersion, isConversationNotFound, readChatDraft, saveChatDraft, saveSelectedConversationId, selectedConversationId as readSelectedConversationId } from "../../api/conversationApi";
import { financialReportsApi, type FinancialFollowup, type FinancialReportDocument, type FinancialReportTurn } from "../../api/financialReportsApi";
import { queryApi } from "../../api/queryApi";
import { FINANCIAL_STOP_LABELS, FinancialReportGroup, FinancialReportResult, relatedFinancialSources } from "./FinancialReportChat";
import { FinancialReportCatalogDialog } from "./FinancialReportCatalog";
import { PlanClarificationForm } from "./PlanClarificationForm";
import { latestStages, queryProgressLabel } from "./queryProgress";
import { readChatNavigationIntent, restoreConversationQuerySettings } from "./conversationSettings";
import type { ConversationTurn, PlanFollowup, QueryClaim, QueryProgressEvent, QueryResponse, QuerySection } from "../../types/api";
import { ClaimEvidence } from "../news/ClaimEvidence";
import { newsWarningLabel, primaryQueryIssue, sectionWarnings } from "../news/newsWarnings";
import { chatWarnings, finalSynthesisMode, hasSimulatedMarketClaims, newsAnswerText, newsAnswerWarnings, newsProcessingWarnings, processingWarnings, uniqueNewsCounts } from "../news/newsPresentation";
import { MarkdownAnswer, type VerifiedCitationTarget } from "./AnswerMarkdown";
import { dailyPriceCard, MarketSqlAnswer, marketCloseComparison } from "./MarketSqlAnswer";
import { useAuth } from "../auth/AuthSession";

export { MarkdownAnswer } from "./AnswerMarkdown";

type TurnStatus = "accepted" | "connecting" | "processing" | "success" | "partial" | "error" | "cancelled";
type FinancialRetry = { label: string; submit: () => void };

type ChatTurn = {
  id: string;
  question: string;
  startedAt: number;
  finishedAt?: number;
  status: TurnStatus;
  progress: QueryProgressEvent[];
  progressAvailable: boolean;
  restored?: boolean;
  financialReply?: boolean;
  reportDocumentId?: string;
  response?: QueryResponse;
  error?: string;
};

const QUICK_PROMPTS = [
  { label: "Tin FPT trong 7 ngày", question: "Tóm tắt các bài về FPT theo ngày đăng trong 7 ngày gần nhất. Nêu ý chính và dẫn link từng bài.", Icon: Clock3 },
  { label: "So sánh FPT và VCB", question: "So sánh diễn biến giá FPT và VCB trong một tháng qua", Icon: TrendingUp },
  { label: "Kiểm tra nguồn tin", question: "Tin tức gần đây về HPG có những nguồn nào và giới hạn xác minh ra sao?", Icon: FileText },
  { label: "Điều gì còn thiếu?", question: "Điều gì chưa có đủ bằng chứng để kết luận về HPG?", Icon: BarChart2 },
];

const AGENT_LABELS: Record<string, string> = {
  general: "Giải thích",
  market: "Thị trường",
  news: "Tin tức",
  financial: "Báo cáo tài chính",
  portfolio: "Danh mục",
  synthesis: "Tổng hợp",
};

type AgentRunStatus = "selected" | "running" | "completed" | "warning" | "not-queried" | "no-result" | "stopped" | "interrupted" | "ended";

const AGENT_STAGES: Record<string, readonly QueryProgressEvent["stage"][]> = {
  general: ["general"],
  market: ["market"],
  news: ["news_storage", "news_discovery", "news_verification", "portfolio_news"],
  financial: ["financial"],
  portfolio: ["portfolio_plan", "portfolio", "portfolio_news"],
  synthesis: ["synthesis", "portfolio_synthesis"],
};

export function deriveAgentStatuses(
  progress: QueryProgressEvent[],
  turnStatus: TurnStatus,
  active: boolean,
  sections: readonly QuerySection[] = [],
) {
  const routing = progress
    .filter((event) => event.stage === "routing" && event.state === "completed" && event.agents?.length)
    .reduce<QueryProgressEvent | undefined>((latest, event) =>
      !latest || event.sequence > latest.sequence ? event : latest, undefined);
  const finished = !active && (turnStatus === "success" || turnStatus === "partial");
  const agents = [...new Set([
    ...(routing?.agents ?? progress.flatMap((event) => event.agents ?? [])),
    ...progress.filter((event) => event.stage !== "routing").flatMap((event) => event.agents ?? []),
    ...(finished ? sections.map((section) => section.service) : []),
  ])];

  return agents.map((agent) => {
    const stages = AGENT_STAGES[agent] ?? [];
    const latest = progress
      .filter((event) =>
        event.stage !== "routing" && (event.agents?.includes(agent) || stages.includes(event.stage)),
      )
      .reduce<QueryProgressEvent | undefined>((current, event) =>
        !current || event.sequence > current.sequence ? event : current, undefined);

    let state: AgentRunStatus = "selected";
    const outcomes = finished ? sections.filter((section) => section.service === agent) : [];
    if (outcomes.length) {
      if (outcomes.every((section) => section.status === "complete" && sectionHasResult(section))) {
        state = "completed";
      } else if (outcomes.some(sectionHasResult)) {
        state = "warning";
      } else {
        state = outcomes.every((section) => section.source_status === "not_queried") ? "not-queried" : "no-result";
      }
    } else if (latest?.state === "running") {
      state = active
        ? "running"
        : turnStatus === "cancelled"
          ? "stopped"
          : turnStatus === "error"
            ? "interrupted"
            : turnStatus === "success" || turnStatus === "partial"
              ? "ended"
              : "selected";
    } else if (latest?.state === "warning") {
      state = "warning";
    } else if (latest?.state === "completed") {
      state = "completed";
    }
    return { agent, state };
  });
}

function agentStatusLabel(status: AgentRunStatus) {
  switch (status) {
    case "selected": return "Được chọn";
    case "running": return "Đang chạy";
    case "completed": return "Hoàn tất";
    case "warning": return "Có giới hạn";
    case "not-queried": return "Chưa truy vấn";
    case "no-result": return "Chưa có kết quả";
    case "stopped": return "Đã dừng";
    case "interrupted": return "Chưa hoàn tất";
    case "ended": return "Kết thúc cùng yêu cầu";
  }
}

function makeTurnId() {
  return globalThis.crypto?.randomUUID?.() ?? `turn-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function parseTimestamp(value: string | null | undefined, fallback: number) {
  if (!value) return fallback;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function restoredStatus(turn: ConversationTurn): TurnStatus {
  switch (turn.status) {
    case "accepted": return "accepted";
    case "running": return "processing";
    case "success": return "success";
    case "partial": return "partial";
    case "cancelled": return "cancelled";
    case "error": return "error";
    default:
      return turn.response?.status === "success" ? "success" : turn.response ? "partial" : "error";
  }
}

function restoreTurn(turn: ConversationTurn, conversationId: string): ChatTurn {
  const now = Date.now();
  const startedAt = parseTimestamp(turn.started_at, now);
  const finishedAt = parseTimestamp(turn.finished_at, now);
  const response = turn.response
    ? {
        ...turn.response,
        conversation_id: turn.response.conversation_id ?? conversationId,
        turn_id: turn.response.turn_id ?? turn.id,
        dataset_snapshot_id: turn.response.dataset_snapshot_id ?? turn.dataset_snapshot_id ?? "",
      }
    : undefined;
  const context = turn.request_context?.context;
  const documentId = typeof context === "object" && context !== null && "document_id" in context
    ? context.document_id : undefined;
  return {
    id: turn.id,
    question: turn.question,
    startedAt,
    finishedAt: turn.finished_at ? finishedAt : undefined,
    status: restoredStatus(turn),
    progress: [],
    progressAvailable: false,
    restored: true,
    financialReply: Boolean(turn.request_options?.financial_followup),
    reportDocumentId: typeof documentId === "string" ? documentId : undefined,
    response,
    error: turn.error ?? undefined,
  };
}

function turnIsInFlight(turn: ConversationTurn) {
  return turn.status === "accepted" || turn.status === "running";
}

function conversationDate(value: string) {
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp)
    ? new Intl.DateTimeFormat("vi-VN", { dateStyle: "medium", timeStyle: "short" }).format(timestamp)
    : "Ngày không xác định";
}

function elapsedLabel(startedAt: number, finishedAt: number | undefined, now: number) {
  const seconds = Math.max(0, Math.floor(((finishedAt ?? now) - startedAt) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

function claimStatement(claim: QueryClaim) {
  if (claim.statement?.trim()) return claim.statement;
  if (claim.value === undefined) return "Chưa có nội dung nhận định";
  return typeof claim.value === "object" ? JSON.stringify(claim.value) : `Giá trị: ${String(claim.value)}`;
}

function sourceCount(claims: QueryClaim[]) {
  return new Set(claims.flatMap((claim) => (claim.evidence ?? []).map((item) => item.source_document_id).filter(Boolean))).size;
}

const incompleteStatuses: Record<string, string> = {
  clarify: "Cần làm rõ",
  review_required: "Cần rà soát nguồn",
};

function plannerFailureIssue(result: QueryResponse) {
  if (result.status !== "partial" || result.dataset_snapshot_id !== "not_queried"
    || result.claims.length || result.sections?.length || result.clarification) return undefined;
  return primaryQueryIssue(result.warnings.filter((warning) => (
    /^(?:ai_query_planner_(?:timeout|unavailable|rate_limited)|ai_query_plan_invalid|ai_query_unavailable_(?:TimeoutError|GeminiUnavailable|GeminiRateLimitError|ValidationError))$/.test(warning)
  )));
}

function AssistantAnswer({ result, service, question, section, title }: {
  result: QueryResponse; service?: QuerySection["service"]; question?: string; section?: QuerySection; title?: string;
}) {
  const newsCounts = uniqueNewsCounts(result.claims);
  const isNews = service === "news" || newsCounts.articles > 0 || result.dataset_snapshot_id.startsWith("news-");
  const synthesisMode = finalSynthesisMode(result.warnings);
  const originalQuestion = question ?? (typeof result.query_plan?.original_question === "string" ? result.query_plan.original_question : "");
  const readableAnswer = newsAnswerText(result.answer, originalQuestion, result.claims, result.warnings);
  const processingCodes = isNews ? newsProcessingWarnings(result.warnings) : processingWarnings(result.warnings);
  const sourceNotQueried = section?.source_status
    ? section.source_status === "not_queried" : result.dataset_snapshot_id === "not_queried";
  const visibleWarnings = (isNews ? newsAnswerWarnings(result.warnings, readableAnswer) : chatWarnings(result.warnings))
    .filter((warning) => !sourceNotQueried || warning !== "query_section_source_limited");
  const issue = primaryQueryIssue(isNews && !result.claims.length ? chatWarnings(result.warnings) : visibleWarnings);
  const warningLabels = [...new Set(visibleWarnings.map(newsWarningLabel))];
  const warningHeading = issue || visibleWarnings.includes("ai_query_planner_fallback") ? "Lưu ý" : "Giới hạn dữ liệu";
  const status = section?.source_status === "insufficient" && result.status === "success"
    ? "insufficient_evidence" : result.status;
  const outcome = queryOutcomeLabel(status, result, section ? [section] : undefined);
  const statusLabel = incompleteStatuses[status]
    ?? (outcome === "Hoàn thành" || outcome === "Hoàn tất một phần" ? outcome : issue?.title ?? outcome);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [selectedClaimIndex, setSelectedClaimIndex] = useState<number | undefined>();
  const claimRefs = useRef<Array<HTMLElement | null>>([]);
  const claims = result.claims ?? [];
  const answer = result.status !== "success" && claims.length === 0
    ? queryProgressLabel(readableAnswer)
    : readableAnswer;
  const quote = service === "market" && status === "success" ? dailyPriceCard(answer, claims) : null;
  const sourceTotal = sourceCount(claims);
  const showEvidenceInfo = !sourceNotQueried && status !== "unavailable" && status !== "error";

  useEffect(() => {
    if (!evidenceOpen || selectedClaimIndex === undefined) return;
    const frame = window.requestAnimationFrame(() => {
      const target = claimRefs.current[selectedClaimIndex];
      target?.scrollIntoView({ block: "nearest" });
      target?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [evidenceOpen, selectedClaimIndex]);

  function openEvidence(target?: VerifiedCitationTarget) {
    setSelectedClaimIndex(target?.claimIndexes[0]);
    setEvidenceOpen(true);
  }

  function openClaim(index: number) {
    setSelectedClaimIndex(index);
    setEvidenceOpen(true);
  }

  const value = result.claims?.[0]?.value;
  const data = value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
  const metricLabels: Record<string, string> = {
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
    <section className="chat-answer" aria-label={title ?? "Câu trả lời"}>
      <div className="chat-answer-heading">
        <span className="chat-answer-mark"><Sparkles size={16} /></span>
        <div>
          <p className="chat-answer-kicker">{title || (quote ? "Thị trường" : "Astro Fi · Kết quả nghiên cứu")}</p>
          <span className={`chat-result-pill ${statusLabel === "Hoàn thành" ? "is-success" : "is-partial"}`}>
            {statusLabel === "Hoàn thành" ? <CheckCircle2 size={13} /> : <TriangleAlert size={13} />} {statusLabel}
          </span>
        </div>
      </div>

      {hasSimulatedMarketClaims(claims) && (
        <p className="chat-answer-warnings" role="note">Dữ liệu thị trường mô phỏng</p>
      )}
      {!isNews && warningLabels.length > 0 && (
        <div className="chat-answer-warnings" role="note" aria-label={warningHeading}>
          <AlertCircle size={16} aria-hidden="true" />
          <div><strong>{warningHeading}</strong><ul>{warningLabels.map((warning) => <li key={warning}>{warning}</li>)}</ul></div>
        </div>
      )}

      {quote ?? <MarkdownAnswer text={answer} citationClaims={claims} onCitation={openEvidence} />}

      {isNews && warningLabels.length > 0 && (
        <div className="news-answer-notes" role="note" aria-label="Lưu ý về kết quả">
          {warningLabels.map((warning) => <p key={warning}>{warning}</p>)}
        </div>
      )}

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

      {data && (
        <div className="insight-grid">
          {Object.entries(metricLabels)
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
      )}

      {showEvidenceInfo && <div className="chat-answer-actions">
        <span className="muted">{service === "market"
          ? "Kết quả thị trường được đối chiếu với dữ liệu nguồn và ngày giao dịch."
          : "Bằng chứng giữ ngày công bố, đoạn trích và mức xác minh của từng nhận định."}</span>
        {claims.length > 0 && (
          <button type="button" className="chat-evidence-button" onClick={() => openEvidence()}>
            <Layers size={15} /> Bằng chứng <span>{claims.length}</span>
            {sourceTotal > 0 && <small>{sourceTotal} tài liệu</small>}
          </button>
        )}
      </div>}

      {showEvidenceInfo && claims.length === 0 && <p className="muted chat-no-claims">{service === "market"
        ? "Chưa có kết quả thị trường đã xác minh."
        : "Chưa có nhận định đủ điều kiện để hiển thị."}</p>}

      <details className="chat-trace-details">
        <summary><span><Layers size={15} /> Chi tiết truy vết</span><ChevronDown size={15} /></summary>
        <dl>
          <div><dt>Mã truy vết</dt><dd><code>{result.trace_id}</code></dd></div>
          {sourceNotQueried
            ? <div><dt>{service === "market" ? "Dữ liệu thị trường" : "Nguồn dữ liệu"}</dt><dd>Chưa truy vấn</dd></div>
            : result.dataset_snapshot_id && <div><dt>Bộ dữ liệu đã chốt</dt><dd><code>{result.dataset_snapshot_id}</code></dd></div>}
        </dl>
        <Link to={`/evidence/${encodeURIComponent(result.trace_id)}`}>Mở trang truy vết đầy đủ <ArrowRight size={14} /></Link>
      </details>

      <AccessibleDialog
        open={evidenceOpen}
        onClose={() => setEvidenceOpen(false)}
        title="Nguồn và bằng chứng"
        description={`${claims.length} nhận định được lưu cùng nguồn gốc, thời điểm và mức xác minh. ${sourceTotal} tài liệu nguồn có mã đối chiếu.`}
        variant="drawer"
        className="chat-evidence-drawer"
      >
        {claims.length ? (
          <>
            <ol className="chat-evidence-index" aria-label="Danh sách nhận định">
              {claims.map((claim, index) => (
                <li key={claim.id ?? `claim-${index}`}>
                  <button type="button" onClick={() => openClaim(index)}>
                    <span>{index + 1}</span><span>{claimStatement(claim)}</span>
                  </button>
                </li>
              ))}
            </ol>
            <div className="chat-evidence-claims">
              {claims.map((claim, index) => (
                <section
                  className={`chat-evidence-claim${selectedClaimIndex === index ? " is-selected" : ""}`}
                  data-source-document-id={claim.evidence?.[0]?.source_document_id ?? undefined}
                  key={claim.id ?? `claim-${index}`}
                  ref={(element) => { claimRefs.current[index] = element; }}
                  tabIndex={-1}
                  aria-label={`Nhận định ${index + 1}`}
                >
                  <div className="chat-evidence-claim-number">Nhận định {index + 1}{claim.id && <code>{claim.id}</code>}</div>
                  <ClaimEvidence claim={claim} />
                </section>
              ))}
            </div>
          </>
        ) : <p className="muted">Chưa có nhận định đủ điều kiện để hiển thị.</p>}
      </AccessibleDialog>
    </section>
  );
}

function isVerifiedFinancialCell(proof: unknown): boolean {
  return proof !== null && typeof proof === "object" && "kind" in proof
    && (proof.kind === "registered_source_cell" || proof.kind === "pinned_exact_cell"
      || proof.kind === "registered_split_cell" || proof.kind === "registered_note_amount");
}

const FINANCIAL_BREAKDOWN_PROOF_COUNTS = new Map([
  ["combined_asset_share", 6], ["growth_and_margin", 4], ["deposit_loan_ratio", 4],
  ["liquidity_and_working_capital", 4], ["reconcile_component_changes", 6], ["change_contribution", 4],
]);

function hasVerifiedFinancialCalculation(section: QuerySection): boolean {
  if (section.status !== "complete" || !section.calculation) return false;
  const { operand_proofs: proofs, comparison, formula, factor } = section.calculation;
  if (comparison !== undefined && (
    !comparison || typeof comparison !== "object" || !("kind" in comparison) || comparison.kind !== "equals"
    || !("matches" in comparison) || typeof comparison.matches !== "boolean"
  )) return false;

  if (!Array.isArray(proofs)) return false;
  const breakdownCount = typeof formula === "string" ? FINANCIAL_BREAKDOWN_PROOF_COUNTS.get(formula) : undefined;
  if (breakdownCount !== undefined) {
    return comparison === undefined && proofs.length === breakdownCount && proofs.every(isVerifiedFinancialCell)
      && hasVerifiedFinancialComparison(section);
  }
  if (formula === "expression") {
    const operandIds = new Set(proofs.map((proof) => proof?.source_id));
    const verifiedIds = section.verified_numerics?.map((proof) => proof.source_id);
    return comparison === undefined && operandIds.size === proofs.length && proofs.every(isVerifiedFinancialCell)
      && verifiedIds?.length === proofs.length && verifiedIds.every((id) => operandIds.has(id))
      && hasVerifiedFinancialComparison(section);
  }
  if (comparison !== undefined || formula === "sum_minus") {
    if (proofs.length !== 3) return false;
  } else if (formula === "multiply") {
    if (proofs.length !== 1 || typeof factor !== "string" || !/^[+-]?[0-9]{1,18}(?:\.[0-9]{1,12})?$/.test(factor)) return false;
  } else if (formula === "add" || formula === "mean") {
    if (proofs.length < 2 || proofs.length > 4) return false;
  } else if (formula === "compare_absolute_changes" || formula === "percent_of_total_change"
    || formula === "magnitude_share_change" || formula === "compare_growth_windows") {
    if (proofs.length !== 4) return false;
    return hasVerifiedFinancialComparison(section);
  } else if (proofs.length !== 2) return false;

  return proofs.every(isVerifiedFinancialCell);
}

function financialSectionSources(section: QuerySection): FinancialReportTurn[] {
  return section.source_turns?.length ? section.source_turns : section.financial ? [section.financial] : [];
}

function sectionHasResult(section: QuerySection): boolean {
  if (section.source_status) return section.source_status === "verified";
  if (section.claims.length) return true;
  if (section.market_query) {
    return section.market_query.rows.some((row) => Object.values(row).some((value) => value != null));
  }
  if (section.service === "financial") {
    return financialSectionSources(section).some((source) =>
      (source.coverage?.verified_parts ?? 0) > 0 || source.publication_validation?.valid === true
      || (section.status === "complete" && source.citations.length > 0));
  }
  return section.status === "complete" && Boolean(section.answer.trim())
    && (section.service === "general" || (section.service === "market" && !section.reason));
}

export function queryOutcomeLabel(status: string, result?: QueryResponse, sections = result?.sections) {
  if (status === "error") return "Có lỗi";
  if (result?.portfolio && !sections?.length) {
    if (status === "success") return "Hoàn thành";
    if (result.portfolio.status === "clarify") return "Cần làm rõ";
    if (result.portfolio.status === "unavailable") return result.portfolio.model
      ? "Chưa đọc được danh mục" : "Chưa lập được kế hoạch";
    if (result.portfolio.status === "source_limited" && !result.portfolio.source) return "Chưa đủ dữ liệu";
    return "Hoàn tất một phần";
  }
  if (!["success", "partial", "source_limited", "insufficient_evidence", "unavailable"].includes(status)) {
    return incompleteStatuses[status] ?? "Chưa có kết quả";
  }
  const hasResults = Boolean(sections?.some(sectionHasResult) || result?.claims.length
    || (result?.financial?.coverage?.verified_parts ?? 0) > 0
    || result?.financial?.publication_validation?.valid === true);
  if (status === "success" && (hasResults || !sections?.length)) return "Hoàn thành";
  if (hasResults) return "Hoàn tất một phần";
  if (result?.clarification || result?.financial?.status === "clarify") return "Cần làm rõ";
  const warnings = [...(result?.warnings ?? []), ...(sections ?? []).flatMap(sectionWarnings)];
  const issue = primaryQueryIssue(warnings.filter((warning) => warning !== "query_section_source_limited"));
  if (issue) return issue.title;
  if ((sections?.length && sections.every((section) => section.source_status === "not_queried"))
      || (!sections?.some((section) => section.source_status === "insufficient" || section.market_query)
        && result?.dataset_snapshot_id === "not_queried")) return "Chưa truy vấn";
  if (status === "unavailable") return "Dịch vụ tạm gián đoạn";
  if (status === "insufficient_evidence" || status === "source_limited"
      || sections?.some((section) => section.source_status === "insufficient"
        || section.status === "source_limited" || section.market_query?.rows.length === 0)) {
    return "Chưa đủ dữ liệu";
  }
  return "Chưa có kết quả";
}

function hasVerifiedFinancialLookup(section: QuerySection): boolean {
  const proof = section.verified_numeric;
  const source = section.financial;
  return section.status === "complete" && !!proof?.source_id && isVerifiedFinancialCell(proof)
    && source?.status === "draft" && source.publication_validation?.valid === true
    && source.publication_validation.source_id === proof.source_id
    && source.citations.some((citation) => citation.source_id === proof.source_id);
}

function hasVerifiedFinancialComparison(section: QuerySection): boolean {
  const validation = section.publication_validation;
  const proofs = section.verified_numerics;
  if (section.status !== "complete" || validation?.valid !== true || !Array.isArray(validation.source_ids)
    || !Array.isArray(proofs) || proofs.length < 2 || !proofs.every(isVerifiedFinancialCell)) return false;
  const sourceIds = new Set(proofs.map((proof) => proof.source_id));
  const citations = new Set(financialSectionSources(section).flatMap((source) => source.citations.map((citation) => citation.source_id)));
  const publicationIds = new Set(validation.source_ids);
  return sourceIds.size === proofs.length && publicationIds.size === proofs.length
    && [...sourceIds].every((id) => publicationIds.has(id) && citations.has(id));
}

function hasVerifiedReportedComparison(section: QuerySection): boolean {
  const source = section.financial;
  const proof = section.comparison_proof;
  if (section.status !== "complete" || source?.status !== "draft" || proof?.bases?.length !== 2) return false;
  const [published, comparable] = proof.bases;
  if (published?.basis !== "published" || comparable?.basis !== "comparable") return false;
  if (published.cell_source_ids.length !== 4 || comparable.cell_source_ids.length !== 4) return false;
  const ids = new Set([...published.cell_source_ids, ...comparable.cell_source_ids,
    proof.reason_source_id, proof.adjustment_source_id]);
  const citations = new Set(source.citations.map((citation) => citation.source_id));
  return ids.size === 10 && [...ids].every((id) => citations.has(id));
}

function responseFinancialSources(response?: QueryResponse): FinancialReportTurn[] {
  return response?.financial ? [response.financial] : (response?.sections ?? []).flatMap(financialSectionSources);
}

type PlannedResultBlock = {
  sections: [QuerySection, ...QuerySection[]];
  sources?: FinancialReportTurn[];
  documentId?: string | null;
};

function sameFinancialTurn(left: FinancialReportTurn, right: FinancialReportTurn): boolean {
  return left.turn_id === right.turn_id && left.revision === right.revision;
}

function plannedResultBlocks(result: QueryResponse): PlannedResultBlock[] {
  const blocks: PlannedResultBlock[] = [];
  const reportBlocks = new Map<string, PlannedResultBlock>();
  const taskBlocks = new Map<string, PlannedResultBlock>();
  const plan = result.query_plan?.tasks;
  for (const section of result.sections ?? []) {
    if (section.service !== "financial" || !result.conversation_id) {
      blocks.push({ sections: [section] });
      reportBlocks.clear();
      taskBlocks.clear();
      continue;
    }
    const sources = financialSectionSources(section);
    const first = sources[0];
    if (!first) {
      if (section.status !== "complete" && Array.isArray(plan)) {
        const task = plan.find((candidate) => candidate?.task_id === section.task_id);
        if (task?.operation === "calculate" && Array.isArray(task.depends_on)) {
          const inputs = task.depends_on.map((id: string) => taskBlocks.get(id));
          const block = inputs[0];
          if (block && inputs.every((input: PlannedResultBlock | undefined) => input === block)) {
            block.sections.push(section);
            continue;
          }
        }
      }
      const previous = blocks.at(-1);
      if (previous && !previous.sources?.length && section.status !== "complete"
        && !section.financial_stop && !section.claims?.length && previous.sections.every((item) => (
          item.service === "financial" && item.status !== "complete" && !item.financial_stop && !item.claims?.length
        ))) {
        previous.sections.push(section);
        continue;
      }
      blocks.push({ sections: [section] });
      continue;
    }
    const documentId = first.document_id;
    const sameReport = documentId && sources.every((source) => source.document_id === documentId);
    let block = sameReport ? reportBlocks.get(documentId) : undefined;
    if (!sameReport && section.calculation) {
      const operandBlocks = [...new Set(taskBlocks.values())].filter((candidate) =>
        candidate.sources?.some((source) => sources.some((operand) => sameFinancialTurn(source, operand))),
      );
      const [firstOperand, ...remainingOperands] = operandBlocks;
      if (firstOperand) {
        block = firstOperand;
        block.documentId = null;
        const blockSources = block.sources ?? (block.sources = []);
        for (const operand of remainingOperands) {
          block.sections.push(...operand.sections);
          for (const source of operand.sources ?? []) {
            if (!blockSources.some((item) => sameFinancialTurn(item, source))) blockSources.push(source);
          }
          blocks.splice(blocks.indexOf(operand), 1);
        }
        for (const [id, candidate] of reportBlocks) {
          if (operandBlocks.includes(candidate)) reportBlocks.set(id, block);
        }
        for (const [id, candidate] of taskBlocks) {
          if (operandBlocks.includes(candidate)) taskBlocks.set(id, block);
        }
      }
    }
    if (!block) {
      block = { sections: [section], sources: [], documentId: sameReport ? documentId : null };
      blocks.push(block);
      if (sameReport) reportBlocks.set(documentId, block);
    } else {
      block.sections.push(section);
    }
    const blockSources = block.sources ?? (block.sources = []);
    for (const source of sources) {
      if (!blockSources.some((item) => sameFinancialTurn(item, source))) {
        blockSources.push(source);
      }
    }
    taskBlocks.set(section.task_id, block);
  }
  return blocks;
}

function financialGroupStatus(sections: QuerySection[], sources: FinancialReportTurn[]): FinancialReportTurn["status"] {
  const [first] = sources;
  if (sections.every((section) => section.status === "complete")) return "draft";
  if (first && sources.every((source) => source.status === first.status)) return first.status;
  return "partial";
}

function financialStopTitle(section: QuerySection): string | undefined {
  const stop = section.financial_stop;
  if (!stop) return undefined;
  const title = FINANCIAL_STOP_LABELS[stop];
  if (stop === "insufficient_evidence" && section.answer?.trim() && section.answer.trim() !== title) {
    return undefined;
  }
  return title;
}

function financialConclusions(
  sections: QuerySection[], sources: FinancialReportTurn[], plan: QueryResponse["query_plan"],
): string[] {
  const normalize = (answer: string) => answer.trim().replace(/\r\n/g, "\n");
  const sourceAnswers = new Set(sources.map((source) => normalize(source.answer)).filter(Boolean));
  const sourceParagraphs = new Set([...sourceAnswers].flatMap((answer) => answer.split(/\n\s*\n/)));
  const added = new Set<string>();
  const conclusions: string[] = [];
  for (const section of sections) {
    if (section.reason === "dependency_not_complete") continue;
    const task = Array.isArray(plan?.tasks)
      ? plan.tasks.find((item) => item?.task_id === section.task_id) : undefined;
    if (task?.operation === "compare" && task.parameters?.comparison === "side_by_side"
      && !section.calculation && hasVerifiedFinancialComparison(section)) continue;
    let text = `\n${normalize(section.answer ?? "")}\n`;
    for (const sourceAnswer of sourceAnswers) {
      text = text.replaceAll(`\n${sourceAnswer}\n`, "\n");
    }
    const answer = text.trim().split(/\n\s*\n/).filter((paragraph) => paragraph && !sourceParagraphs.has(paragraph)).join("\n\n");
    if (answer && !added.has(answer)) {
      added.add(answer);
      conclusions.push(answer);
    }
  }
  return conclusions;
}

function financialOperandsInSummary(summary: string, sections: QuerySection[], sources: FinancialReportTurn[]) {
  const amounts = new Map<string, number>();
  for (const match of summary.matchAll(/(?<![\d.,−-])([-−]?\d+(?:\.\d{3})*)\s+(triệu đồng|đồng)(?!\p{L})/gu)) {
    const key = `${match[1]!.replaceAll(".", "").replace("−", "-")}:${match[2]}`;
    amounts.set(key, (amounts.get(key) ?? 0) + 1);
  }
  const byAmount = new Map<string, Map<FinancialReportTurn, string>>();
  for (const section of sections) {
    const proofs = section.calculation?.operand_proofs;
    if (!Array.isArray(proofs)) continue;
    for (const proof of proofs) {
      if (typeof proof.value !== "string" || !/^-?\d+$/.test(proof.value) || typeof proof.label !== "string") continue;
      const unit = proof.unit === "vnd" ? "đồng" : proof.unit === "million_vnd" ? "triệu đồng" : undefined;
      if (!unit) continue;
      const key = `${proof.value}:${unit}`;
      const source = sources.find((turn) => turn.document_id && turn.document_id === proof.document_id
        && turn.status === "draft" && turn.citations.length === 1 && turn.citations[0]?.source_id === proof.source_id
        && turn.publication_validation?.valid && turn.publication_validation.source_id === proof.source_id);
      if (!source) continue;
      const matching = byAmount.get(key) ?? new Map<FinancialReportTurn, string>();
      matching.set(source, proof.label.split(/<br\s*\/?>/i)[0]!.trim());
      byAmount.set(key, matching);
    }
  }
  return new Map([...byAmount].filter(([key, sources]) => (amounts.get(key) ?? 0) >= sources.size)
    .flatMap(([, sources]) => [...sources]));
}

export function PlanQueryResult({ result, current, question, disabled = false, documents = [], onFinancialReply, onPlanReply, onFinancialAlternative, financialRetry }: {
  result: QueryResponse;
  current: boolean;
  question?: string;
  disabled?: boolean;
  documents?: FinancialReportDocument[];
  onFinancialReply: (text: string, followup: FinancialFollowup) => void;
  onPlanReply: (text: string, followup?: PlanFollowup) => void;
  onFinancialAlternative?: (question: string) => void;
  financialRetry?: (source: FinancialReportTurn) => FinancialRetry | undefined;
}) {
  const planningIssue = plannerFailureIssue(result);
  if (planningIssue) return <section className="chat-answer financial-report-exchange" aria-label="Trạng thái phân tích câu hỏi">
    <p className="financial-report-status">{planningIssue.title}</p>
    <MarkdownAnswer text={queryProgressLabel(result.answer.trim() || planningIssue.detail)} />
    {result.trace_id && <Link className="chat-history-button" to={`/evidence/${result.trace_id}`}>Mở trang truy vết đầy đủ</Link>}
  </section>;
  const standaloneSection = result.sections?.length === 1 ? result.sections[0] : undefined;
  const comparison = marketCloseComparison(standaloneSection);
  const compactMarket = standaloneSection?.service === "market" && standaloneSection.status === "complete"
    && Boolean(standaloneSection.market_query?.rows.length);
  const hasOnlyFinancialDetails = !!result.sections?.length && !!result.conversation_id
    && result.sections.every((section) => section.service === "financial");
  const marketNewsNarrative = !result.clarification && !!result.sections?.some((section) => section.service === "news")
    && result.sections.every((section) => section.service === "market" || section.service === "news")
    && result.sections.some((section) => section.service === "market" && section.status === "complete"
      && !!section.market_query?.narrative?.trim());
  const synthesisAnswer = compactMarket || marketNewsNarrative || (hasOnlyFinancialDetails && result.status === "partial")
    ? undefined : result.synthesis?.answer.trim();
  const summarizedTasks = result.financial_summary?.task_ids;
  const isSummarizedCalculation = (section: QuerySection) =>
    (summarizedTasks === undefined || summarizedTasks.includes(section.task_id)) && hasVerifiedFinancialCalculation(section);
  const financialSummary = result.financial_summary?.answer.trim();
  const synthesisUsesFixture = hasSimulatedMarketClaims(result.claims)
    || (result.sections ?? []).some((section) => section.service === "market" && hasSimulatedMarketClaims(section.claims));
  const plannerPartialFallback = "ai_query_planner_partial_fallback";
  const shownFinancialOutages = new Set<string>();
  const shownFinancialStops = new Set<string>();
  const blocks = plannedResultBlocks(result);
  const summarySections = (result.sections ?? []).filter(isSummarizedCalculation);
  const summaryBlock = financialSummary && summarySections.length > 0
    && (summarizedTasks === undefined || summarizedTasks.every((id) => summarySections.some((section) => section.task_id === id)))
    ? blocks.find((block) => block.sources?.length && summarySections.every((section) => block.sections.includes(section)))
    : undefined;
  let remainingRelated = relatedFinancialSources(blocks.flatMap((block) => block.sources ?? [])).slice(0, 3);
  const reportFor = (id: string | null) => id ? documents.find((item) => item.document_id === id) : undefined;
  const sectionTitle = (section: QuerySection) => {
    if (section.title?.trim()) return section.title.trim();
    const siblings = result.sections?.filter((item) => item.service === section.service) ?? [];
    return siblings.length > 1 ? `${AGENT_LABELS[section.service]} · Phần ${siblings.indexOf(section) + 1}` : undefined;
  };
  return <>
    {synthesisAnswer && <section className="chat-answer" aria-label="Tổng hợp">
      <h3 className="chat-answer-kicker">Tổng hợp</h3>
      {synthesisUsesFixture && <p className="chat-answer-warnings" role="note">Tổng hợp có dữ liệu thị trường mô phỏng</p>}
      <div className="markdown-answer">
        {synthesisAnswer.split(/\r?\n\s*\r?\n/).map((paragraph, index) => <p key={index}>{paragraph}</p>)}
      </div>
    </section>}
    {result.warnings.includes(plannerPartialFallback) && <div className="chat-answer-warnings" role="note">
      <AlertCircle size={16} aria-hidden="true" />
      {newsWarningLabel(plannerPartialFallback)}
    </div>}
    {blocks.map((block) => {
      const { sections, sources, documentId } = block;
      const section = sections[0];
      const warnings = sectionWarnings(section);
      const title = sectionTitle(section);
      if (section.service === "market" && section.market_query) {
        return <MarketSqlAnswer key={section.task_id} section={section} traceId={result.trace_id} comparison={comparison}
          question={question} coveredBySynthesis={Boolean(synthesisAnswer)} title={title}
          conclusion={compactMarket ? result.synthesis?.market_conclusion : undefined}
          savedExplanation={compactMarket && !result.synthesis?.market_conclusion ? result.synthesis?.answer : undefined} />;
      }
      if (section.service === "general") {
        const explanation = <>
          <MarkdownAnswer text={section.answer ?? ""} />
          {section.status === "complete" && <p className="muted">
            Nội dung khái niệm, không phải số liệu thị trường đã truy vấn.
          </p>}
        </>;
        return <section key={section.task_id} className="chat-answer" aria-label={title ?? "Giải thích chung"}>
          {synthesisAnswer && section.status === "complete" ? <details className="chat-trace-details">
            <summary>Nội dung từ tác nhân giải thích</summary>
            {explanation}
          </details> : <>
            <h3 className="chat-answer-kicker">{title ?? "Giải thích"}</h3>
            {explanation}
          </>}
        </section>;
      }
      if (result.conversation_id && sources?.length) {
        const stopTitle = section.financial_stop && sections.every((item) => item.financial_stop === section.financial_stop)
          ? financialStopTitle(section) : undefined;
        const calculations = sections.filter((item) => item.calculation);
        const verifiedCalculation = calculations.length > 0
          && sections.every((item) => item.status === "complete")
          && calculations.every(hasVerifiedFinancialCalculation);
        const verifiedPublication = sections.every((item) => (
          hasVerifiedFinancialComparison(item) || hasVerifiedFinancialLookup(item) || hasVerifiedReportedComparison(item)
        ));
        const notices = new Set<string>();
        for (const item of sections) {
          if (item.reason === "dependency_not_complete") {
            notices.add("Chưa thể hoàn tất phép tính vì chưa xác minh đủ số liệu nguồn.");
          } else if (item.financial_stop) {
            const title = financialStopTitle(item);
            if (title && title !== stopTitle) notices.add(title);
          } else {
            const issue = primaryQueryIssue(sectionWarnings(item));
            if (issue) {
              const answer = item.answer?.trim().replace(/[.!?]$/, "");
              if (!answer || answer === issue.title) notices.add(issue.detail);
            } else if (item.calculation && !hasVerifiedFinancialCalculation(item)) {
              notices.add("Chưa xác nhận kết quả tính. Cần đối chiếu các ô nguồn.");
            }
          }
        }
        const inlineSummary = block === summaryBlock ? financialSummary : undefined;
        const conclusions = financialConclusions(inlineSummary
          ? sections.filter((item) => !isSummarizedCalculation(item)) : sections, sources, result.query_plan);
        const relatedSources = remainingRelated.filter((item) => sources.includes(item.result));
        remainingRelated = remainingRelated.filter((item) => !relatedSources.includes(item));
        return <FinancialReportGroup key={section.task_id}
          results={sources} conversationId={result.conversation_id}
          reportTitle={documentId ? sources[0]?.report_title || reportFor(documentId)?.title : undefined}
          reportTitleFor={(source) => reportFor(source.document_id)?.title}
          reportPeriodFor={(source) => reportFor(source.document_id)?.period ?? undefined}
          status={financialGroupStatus(sections, sources)}
          statusTitle={stopTitle ?? (verifiedCalculation || verifiedPublication ? "Đã đối chiếu nguồn PDF" : undefined)}
          pending={current} disabled={disabled} onReply={onFinancialReply}
          retryFor={current ? financialRetry : undefined}
          notices={[...notices].map((notice) => <p key={notice} className="financial-report-status" role="note">{notice}</p>)}
          conclusion={<>
            {inlineSummary && <MarkdownAnswer text={inlineSummary} />}
            {conclusions.map((answer) => <MarkdownAnswer key={answer} text={answer} />)}
          </>}
          summarizedOperands={inlineSummary ? financialOperandsInSummary(inlineSummary, summarySections, sources) : undefined}
          relatedSources={relatedSources}
        />;
      }
      if (section.service === "financial" && section.financial_stop) {
        const alternative = section.financial_stop === "report_missing" ? section.financial_alternative : undefined;
        const alternativeQuestion = alternative?.question ?? "";
        const title = financialStopTitle(section);
        const stop = JSON.stringify([section.financial_stop, section.answer.trim(), alternative?.document_id, alternativeQuestion]);
        if (shownFinancialStops.has(stop)) return null;
        shownFinancialStops.add(stop);
        return <section key={section.task_id} className="chat-answer financial-report-exchange" aria-label="Kết quả báo cáo tài chính">
          {title && <p className="financial-report-status">{title}</p>}
          <div className="financial-report-answer">{queryProgressLabel(section.answer)}</div>
          {alternative && alternativeQuestion && onFinancialAlternative && (
            <button type="button" className="chat-history-button financial-alternative" disabled={disabled}
              onClick={() => onFinancialAlternative(alternativeQuestion)}>
              Xem {alternative.title} ({alternative.period_end.split("-").reverse().join("/")})
            </button>
          )}
        </section>;
      }
      if (section.service === "financial" && !sources?.length && section.status !== "complete" && !section.claims?.length) {
        const causes = sections.filter((item) => item.reason !== "dependency_not_complete");
        const messages = [...new Set((causes.length ? causes : sections).map((item) => (
          item.answer?.trim() || primaryQueryIssue(sectionWarnings(item))?.detail || "Chưa thể hoàn tất phần báo cáo tài chính."
        )))];
        if (messages.every((message) => shownFinancialOutages.has(message))) return null;
        const heading = section.source_status
          ? queryOutcomeLabel(section.status, undefined, sections) : "Cần kiểm tra lại";
        return <section key={section.task_id} className="chat-answer financial-report-exchange" aria-label={title ?? "Kết quả báo cáo tài chính"}>
          {title && <h3 className="chat-answer-kicker">{title}</h3>}
          <p className="financial-report-status">{heading}</p>
          {messages.filter((message) => !shownFinancialOutages.has(message)).map((message) => {
            shownFinancialOutages.add(message);
            return <p key={message} className="financial-report-answer">{queryProgressLabel(message)}</p>;
          })}
          {result.trace_id && <Link className="chat-history-button" to={`/evidence/${result.trace_id}`}>Mở trang truy vết đầy đủ</Link>}
        </section>;
      }
      return <AssistantAnswer key={section.task_id} service={section.service} question={question} section={section} title={title} result={{
        ...result, status: section.status === "complete" ? "success" : section.status,
        answer: section.answer ?? "", claims: section.claims ?? [], warnings,
        dataset_snapshot_id: section.dataset_snapshot_id ?? ((result.sections?.length ?? 0) <= 1 ? result.dataset_snapshot_id : ""),
        financial: undefined, sections: undefined, clarification: undefined,
      }} />;
    })}
    {result.clarification && <PlanClarificationForm
      clarification={result.clarification} turnId={result.turn_id ?? ""}
      disabled={disabled || !current || !result.turn_id}
      onReply={onPlanReply} />}
  </>;
}

function turnStatusLabel(status: TurnStatus, response?: QueryResponse) {
  switch (status) {
    case "accepted": return "Đã tiếp nhận";
    case "connecting": return "Đang kết nối";
    case "processing": return "Đang xử lý";
    case "success":
    case "partial": return response ? queryOutcomeLabel(response.status, response) : "Chưa có kết quả";
    case "error": return "Có lỗi";
    case "cancelled": return "Đã hủy";
  }
}

function statusIcon(status: TurnStatus) {
  switch (status) {
    case "accepted": return <CircleDot size={15} />;
    case "connecting":
    case "processing": return <LoaderCircle size={15} className="chat-spin" />;
    case "success": return <CheckCircle2 size={15} />;
    case "partial": return <TriangleAlert size={15} />;
    case "error": return <XCircle size={15} />;
    case "cancelled": return <CircleStop size={15} />;
  }
}

function PortfolioNews({ news }: { news: NonNullable<NonNullable<QueryResponse["portfolio"]>["news"]> }) {
  const date = new Intl.DateTimeFormat("vi-VN", { day: "numeric", month: "numeric", timeZone: "Asia/Ho_Chi_Minh" });
  return (
    <section className="chat-answer chat-portfolio-news" aria-label="Tin liên quan đến danh mục">
      <h3 className="chat-answer-kicker">Tin liên quan đến danh mục</h3>
      {news.status === "unavailable" ? <p>Chưa đọc được kho tin trong lượt này.</p>
        : news.status === "empty" ? <p>{news.holding_count === 0
          ? "Danh mục chưa có mã cổ phiếu đang nắm giữ."
          : "Chưa tìm được sự kiện nổi bật có nguồn đủ rõ về các mã đang nắm giữ."}</p>
          : <ul>{news.items.map((item) => (
            <li key={item.url}>
              <span className="muted">{item.tickers.join(", ")} · {date.format(new Date(item.published_at))} · {item.source}</span>
              <a href={item.url} target="_blank" rel="noreferrer">{item.title}</a>
              {item.evidence && <p>{item.evidence}</p>}
            </li>
          ))}</ul>}
      {news.window_start && news.window_end && <p className="muted">
        Tin đã thu thập từ {date.format(new Date(news.window_start))} đến {date.format(new Date(news.window_end))}.
      </p>}
    </section>
  );
}

function ProgressPanel({ turn, now, active, onCancel }: {
  turn: ChatTurn;
  now: number;
  active: boolean;
  onCancel: () => void;
}) {
  const stages = latestStages(turn.progress);
  const runningOperations = (active ? [...stages.values()] : [])
    .filter((event) => event.state === "running")
    .sort((left, right) => left.sequence - right.sequence);
  const latestEvent = turn.progress.at(-1);
  const logRef = useRef<HTMLOListElement | null>(null);
  useEffect(() => {
    if (active && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [active, turn.progress.length]);
  const agents = deriveAgentStatuses(turn.progress, turn.status, active, turn.response?.sections);
  const statusLabel = turnStatusLabel(turn.status, turn.response);
  const statusTone = turn.status === "success" && statusLabel !== "Hoàn thành" ? "partial" : turn.status;
  const duration = elapsedLabel(turn.startedAt, turn.finishedAt, now);
  const sections = turn.response?.sections;
  const singleResult = sections?.length === 1 ? sections[0] : undefined;
  const compactMarket = !active && turn.progressAvailable && singleResult?.service === "market" &&
    Boolean(singleResult.market_query);
  const agentRow = agents.length > 0 && (
    <div className="chat-agent-row" aria-label="Trạng thái tác nhân được máy chủ chọn">
      <span>Tác nhân</span>
      <div>{agents.map(({ agent, state }) => (
        <span className={`chat-agent-chip status-${state}`} key={agent} aria-label={`${AGENT_LABELS[agent] ?? agent}: ${agentStatusLabel(state)}`}>
          <span aria-hidden="true" />
          <span className="chat-agent-name">{AGENT_LABELS[agent] ?? agent}</span>
          <span className="chat-agent-state">{agentStatusLabel(state)}</span>
        </span>
      ))}</div>
    </div>
  );

  return (
    <section className={`chat-progress-card ${active ? "is-active" : "is-finished"} status-${statusTone}`} aria-label="Tiến trình xử lý">
      <div className="chat-progress-topline">
        <span className="chat-assistant-avatar"><AstroFiLogo size={24} /></span>
        <div className="chat-progress-title">
          <span>Astro Fi</span>
          <strong className={`chat-progress-status status-${statusTone}`} role={active ? "status" : undefined} aria-live={active ? "polite" : undefined}>
            {statusIcon(statusTone)} {statusLabel}
          </strong>
        </div>
        <span className="chat-elapsed"><Clock3 size={13} /> {duration}</span>
        {active && (
          <button className="chat-cancel-button" type="button" onClick={onCancel} aria-label="Hủy yêu cầu" title="Hủy yêu cầu">
            <CircleStop size={15} /> <span>Dừng</span>
          </button>
        )}
      </div>

      {turn.response ? (!compactMarket && (
        <div className="chat-progress-summary" aria-label="Tóm tắt tiến trình">
          {turn.progressAvailable ? (
            <><span>{turn.progress.length} mốc xử lý</span>{agents.length > 0 && <>
              <span aria-hidden="true" className="chat-summary-divider" /><span>{agents.length} tác nhân</span>
            </>}</>
          ) : <span>Đã lưu câu trả lời · chi tiết tiến trình chưa được lưu</span>}
        </div>
      )) : (
        <div className="chat-active-step" role={active ? "status" : undefined} aria-live={active ? "polite" : undefined}>
          <span className={`chat-step-orb ${active ? "is-pulsing" : ""}`} aria-hidden="true"><span /></span>
          <div>
            {runningOperations.length > 1 ? (
              <strong>{runningOperations.length} thao tác đang chạy đồng thời</strong>
            ) : runningOperations.length === 1 ? (
              <strong>{queryProgressLabel(runningOperations[0]?.label ?? "Đang xử lý")}</strong>
            ) : turn.restored && turn.status === "processing" ? (
              <strong>Máy chủ ghi nhận yêu cầu đang xử lý</strong>
            ) : turn.restored && turn.status === "accepted" ? (
              <strong>Máy chủ đã tiếp nhận yêu cầu</strong>
            ) : turn.status === "connecting" ? (
              <strong>Đang kết nối với dịch vụ truy vấn…</strong>
            ) : latestEvent?.state === "warning" ? (
              <strong>Cảnh báo từ máy chủ: {queryProgressLabel(latestEvent.label)}</strong>
            ) : active ? (
              <strong>Đang chờ sự kiện tiếp theo từ máy chủ</strong>
            ) : (
              <strong>{statusLabel}</strong>
            )}
            {runningOperations.length > 1 ? (
              <ul className="chat-running-operations">
                {runningOperations.map((event) => <li key={`${event.sequence}-${event.stage}`}><strong>{queryProgressLabel(event.label)}</strong>{event.detail && <span>{queryProgressLabel(event.detail)}</span>}</li>)}
              </ul>
            ) : runningOperations[0]?.detail ? (
              <p>{queryProgressLabel(runningOperations[0].detail)}</p>
            ) : latestEvent?.state === "warning" ? (
              <p>{queryProgressLabel(latestEvent.detail || "Máy chủ đã ghi nhận một giới hạn trong quá trình xử lý.")}</p>
            ) : turn.restored && !turn.progressAvailable ? (
              <p>Chi tiết tiến trình của lượt này không được lưu.</p>
            ) : !turn.progress.length && turn.status === "connecting" ? (
              <p>Chưa nhận mốc xử lý từ máy chủ.</p>
            ) : null}
            {turn.error && <p className="chat-progress-error-text">{queryProgressLabel(turn.error)}</p>}
            {turn.status === "cancelled" && <p>Yêu cầu đã được dừng ở giao diện.</p>}
          </div>
        </div>
      )}

      {!compactMarket && agentRow}

      {turn.progressAvailable ? <details className="chat-execution-log">
        <summary><span>Nhật ký xử lý</span><span>{turn.progress.length} mốc <ChevronDown size={14} /></span></summary>
        {compactMarket && agentRow}
        <ol ref={logRef}>
          {turn.progress.map((event) => {
            const pending = event.state === "running" && stages.get(event.stage)?.sequence === event.sequence;
            return (
            <li className={`chat-log-entry event-${event.state}`} key={`${event.sequence}-${event.stage}`}>
              <span className="chat-log-icon" aria-hidden="true">
                {pending && active
                  ? <LoaderCircle className="chat-spin" size={14} />
                  : event.state === "running"
                    ? <CircleDot size={14} />
                    : event.state === "warning"
                      ? <TriangleAlert size={14} />
                      : <CheckCircle2 size={14} />}
              </span>
              <div className="chat-log-copy">
                <div className="chat-log-heading">
                  <strong>{queryProgressLabel(event.label)}</strong>
                  <span>
                    {pending && !active
                      ? turn.status === "cancelled" ? "Đã dừng" : turn.status === "error" ? "Dừng do lỗi" : "Đã kết thúc"
                      : `${(event.elapsed_ms / 1000).toFixed(1)} giây`}
                  </span>
                </div>
                {event.detail && <p>{queryProgressLabel(event.detail)}</p>}
                {event.counts && (
                  <div className="chat-counts">
                    {event.counts.articles !== undefined && <span>{event.counts.articles.toLocaleString("vi-VN")} {event.stage === "news_discovery" ? "bài mới" : "bài được chọn"}</span>}
                    {event.counts.claims !== undefined && <span>{event.counts.claims.toLocaleString("vi-VN")} nhận định</span>}
                    {event.counts.documents !== undefined && <span>{event.counts.documents.toLocaleString("vi-VN")} tài liệu</span>}
                  </div>
                )}
                {event.agents && event.agents.length > 0 && (
                  <div className="chat-log-agents">{event.agents.map((agent) => <span key={agent}>{AGENT_LABELS[agent] ?? agent}</span>)}</div>
                )}
              </div>
            </li>
            );
          })}
          {!turn.progress.length && <li className="chat-log-empty">{turn.status === "connecting" || turn.status === "processing" || turn.status === "accepted" ? "Đang chờ máy chủ gửi mốc xử lý đầu tiên." : "Máy chủ không gửi mốc tiến trình cho lượt này."}</li>}
        </ol>
      </details> : <p className="chat-log-empty chat-log-unavailable">Chi tiết tiến trình của lượt này không được lưu.</p>}
    </section>
  );
}

function useFinancialReportCatalog() {
  return useQuery({
    queryKey: ["financial-report-catalog"],
    queryFn: ({ signal }) => financialReportsApi.catalog(signal),
    staleTime: 60_000,
    retry: false,
  });
}

function ChatSessionState() {
  const auth = useAuth();
  const [catalogOpen, setCatalogOpen] = useState(false);
  const catalogTrigger = useRef<HTMLButtonElement>(null);
  const catalog = useFinancialReportCatalog();
  return <main className="page-shell chat-page chat-workspace">
    <section className={`chat-restore-state${auth.error ? " is-error" : ""}`} role={auth.error ? "alert" : "status"}>
      {auth.error ? <AlertCircle size={20} /> : <LoaderCircle className="chat-spin" size={20} />}
      <div>
        <h1>{auth.error ? "Chưa kiểm tra được phiên hỏi đáp" : "Đang mở phiên hỏi đáp…"}</h1>
        {auth.error && <>
          <p>Kiểm tra lại phiên để mở đúng lịch sử và tiếp tục hỏi đáp.</p>
          <button type="button" onClick={() => void auth.refresh()}><RefreshCw size={14} /> Kiểm tra lại phiên</button>
        </>}
      </div>
    </section>
    <div className="chat-restore-actions">
      <button type="button" ref={catalogTrigger} onClick={() => setCatalogOpen(true)}><FileText size={15} /> Báo cáo đang có</button>
      <Link to="/market">Thị trường</Link>
      <Link to="/news">Tin tức</Link>
    </div>
    <FinancialReportCatalogDialog
      open={catalogOpen}
      onClose={() => setCatalogOpen(false)}
      returnFocusRef={catalogTrigger}
      catalog={catalog.data}
      loading={catalog.isPending}
      refreshing={catalog.isFetching}
      failed={catalog.isError}
      onReload={() => void catalog.refetch()}
      onSelect={() => undefined}
      allowAsk={false}
    />
  </main>;
}

export function ChatConversationPage() {
  const auth = useAuth();
  // A cookie can identify an account before /auth/session has resolved. Mounting
  // the workspace early would fetch that account's history under a guest shell.
  if (auth.pending || auth.error || auth.enabled === null) return <ChatSessionState />;
  return <ChatWorkspace />;
}

function ChatWorkspace() {
  const auth = useAuth();
  const queryClient = useQueryClient();
  const financialCatalog = useFinancialReportCatalog();
  const financialEnabled = financialCatalog.data?.unified_chat_enabled === true;
  const location = useLocation();
  const navigate = useNavigate();
  const [question, setQuestion] = useState(readChatDraft);
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [selectedConversation, setSelectedConversation] = useState<string | null>(readSelectedConversationId);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [reportCatalogOpen, setReportCatalogOpen] = useState(false);
  const [selectedReport, setSelectedReport] = useState<FinancialReportDocument | null>(null);
  const [portfolioOwner, setPortfolioOwner] = useState<string | null>(null);
  const [portfolioConsentOwner, setPortfolioConsentOwner] = useState<string | null>(null);
  const [checkingPortfolioConsent, setCheckingPortfolioConsent] = useState(false);
  const [portfolioConsentError, setPortfolioConsentError] = useState<string | null>(null);
  const portfolioToggleRef = useRef<HTMLButtonElement>(null);
  const [chosenAccount, setChosenAccount] = useState("");
  const usePortfolio = Boolean(auth.user && portfolioOwner === auth.user.id);
  const portfolioAccounts = useQuery({
    queryKey: ["chat-portfolio-accounts", auth.user?.id],
    queryFn: ({ signal }) => queryApi.portfolioAccounts(signal),
    enabled: usePortfolio,
    retry: false,
    gcTime: 0,
  });
  const availableAccounts = portfolioAccounts.data?.accounts ?? [];
  const selectedAccount = !usePortfolio ? undefined
    : availableAccounts.find((account) => account.account_no === chosenAccount)?.account_no
      ?? (availableAccounts.length === 1 ? availableAccounts[0]?.account_no : undefined);

  async function togglePortfolio() {
    const user = auth.user?.id;
    if (!user || checkingPortfolioConsent) return;
    setChosenAccount("");
    setSubmissionError(null);
    setPortfolioConsentError(null);
    if (usePortfolio) {
      setPortfolioOwner(null);
      return;
    }
    const owner = conversationBrowserOwnerVersion();
    setCheckingPortfolioConsent(true);
    try {
      const consent = await queryApi.portfolioConsent();
      if (owner !== conversationBrowserOwnerVersion()) return;
      if (consent.allowed) setPortfolioOwner(user);
      else setPortfolioConsentOwner(user);
    } catch (error) {
      if (owner === conversationBrowserOwnerVersion()) {
        setSubmissionError(error instanceof Error ? error.message : "Chưa bật được Danh mục.");
      }
    } finally {
      setCheckingPortfolioConsent(false);
    }
  }

  async function savePortfolioConsent(allowed: boolean) {
    const user = auth.user?.id;
    if (!user || (allowed && user !== portfolioConsentOwner) || checkingPortfolioConsent) return;
    const owner = conversationBrowserOwnerVersion();
    setCheckingPortfolioConsent(true);
    setPortfolioConsentError(null);
    try {
      const consent = await queryApi.setPortfolioConsent(user, allowed);
      if (owner !== conversationBrowserOwnerVersion()) return;
      setPortfolioConsentOwner(null);
      setPortfolioOwner(consent.allowed ? user : null);
    } catch (error) {
      if (owner !== conversationBrowserOwnerVersion()) return;
      const message = error instanceof Error ? error.message : "Chưa lưu được lựa chọn.";
      if (allowed) setPortfolioConsentError(message);
      else setSubmissionError(message);
    } finally {
      setCheckingPortfolioConsent(false);
    }
  }
  const [focusComposerAfterCatalog, setFocusComposerAfterCatalog] = useState(false);
  const [historyActionError, setHistoryActionError] = useState<string | null>(null);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const [preparingConversation, setPreparingConversation] = useState(false);
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [asOf, setAsOf] = useState("");
  const [snapshotId, setSnapshotId] = useState("");
  const [newsMode, setNewsMode] = useState<"auto" | "live" | "snapshot">("auto");
  const history = useInfiniteQuery({
    queryKey: ["conversation-history"],
    queryFn: ({ pageParam }) => conversationApi.list(pageParam),
    initialPageParam: 0,
    getNextPageParam: (lastPage) => lastPage.has_more ? lastPage.offset + lastPage.limit : undefined,
    staleTime: 15_000,
    retry: false,
  });
  const detail = useQuery({
    queryKey: ["conversation-history", "detail", selectedConversation],
    queryFn: ({ signal }) => conversationApi.detail(selectedConversation!, signal),
    enabled: !!selectedConversation,
    retry: false,
    refetchInterval: (query) => query.state.data?.turns.some(turnIsInFlight) ? 2_500 : false,
    refetchIntervalInBackground: false,
  });
  const activeTurnRef = useRef<string | null>(null);
  const preparingRef = useRef(false);
  const settingsConversationRef = useRef<string | null | undefined>(undefined);
  const abortControllerRef = useRef<AbortController | null>(null);
  const consumedPrefillKeyRef = useRef<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const reportCatalogTriggerRef = useRef<HTMLButtonElement>(null);
  const followsConversationEndRef = useRef(true);
  const previousTurnCountRef = useRef(0);
  const busy = activeTurnId !== null || preparingConversation;
  const hasConversation = turns.length > 0;
  const latestTurn = turns.at(-1);
  const latestCompletedTurn = turns.filter((turn) => (turn.status === "success" || turn.status === "partial")
    && turn.response?.financial?.status !== "temporarily_unavailable").at(-1);
  const latestFinancialSources = responseFinancialSources(latestCompletedTurn?.response);
  const previousFinancial = latestCompletedTurn?.response?.financial
    ?? latestFinancialSources.find((source) => source.status === "clarify");
  const clarificationNeedsRestart = latestCompletedTurn && turns.slice(turns.indexOf(latestCompletedTurn) + 1)
    .some((turn) => turn.response?.financial?.restart_from_turn_id === previousFinancial?.turn_id);
  const pendingClarification = previousFinancial?.status === "clarify"
    && !clarificationNeedsRestart ? latestCompletedTurn?.id : undefined;
  const remoteTurnPending = turns.some((turn) => turn.restored && (turn.status === "accepted" || turn.status === "processing"));
  const restoringConversation = !!selectedConversation && detail.isPending;
  const showingConversation = hasConversation || restoringConversation || (detail.isError && !detail.data);

  useEffect(() => {
    if (!detail.data || !selectedConversation || detail.data.id !== selectedConversation) return;
    setTurns((current) => {
      const currentById = new Map(current.map((turn) => [turn.id, turn]));
      const restored = detail.data.turns.map((saved) => {
        const serverTurn = restoreTurn(saved, detail.data.id);
        const local = currentById.get(saved.id);
        if (!local) return serverTurn;
        currentById.delete(saved.id);
        const liveRequest = activeTurnRef.current === saved.id;
        const keepLocalCancellation = local.status === "cancelled" && turnIsInFlight(saved);
        return {
          ...serverTurn,
          progress: local.progress,
          progressAvailable: local.progressAvailable || local.progress.length > 0,
          restored: local.restored,
          financialReply: serverTurn.financialReply || local.financialReply,
          status: liveRequest || keepLocalCancellation ? local.status : serverTurn.status,
          response: serverTurn.response ?? local.response,
          error: serverTurn.error ?? local.error,
          finishedAt: serverTurn.finishedAt ?? local.finishedAt,
        };
      });
      return [...restored, ...currentById.values()];
    });
  }, [detail.data, selectedConversation]);

  useEffect(() => {
    if (!selectedConversation) {
      if (settingsConversationRef.current !== null) {
        setAsOf("");
        setSnapshotId("");
        setNewsMode("auto");
        settingsConversationRef.current = null;
      }
      return;
    }
    if (!detail.data || detail.data.id !== selectedConversation || settingsConversationRef.current === selectedConversation) return;
    settingsConversationRef.current = selectedConversation;
    const settings = restoreConversationQuerySettings(detail.data.turns.at(-1));
    setAsOf(settings.asOf);
    setSnapshotId(settings.snapshotId);
    setNewsMode(settings.newsMode);
  }, [detail.data, selectedConversation]);

  useEffect(() => () => abortControllerRef.current?.abort(), []);

  useEffect(() => {
    const trackConversationEnd = () => {
      const distanceFromEnd = document.documentElement.scrollHeight - (window.scrollY + window.innerHeight);
      followsConversationEndRef.current = distanceFromEnd <= 260;
    };
    trackConversationEnd();
    window.addEventListener("scroll", trackConversationEnd, { passive: true });
    return () => window.removeEventListener("scroll", trackConversationEnd);
  }, []);

  useEffect(() => {
    const intent = readChatNavigationIntent(location.state);
    if (!intent || consumedPrefillKeyRef.current === location.key) return;
    if (intent.newConversation && (busy || remoteTurnPending)) return;
    consumedPrefillKeyRef.current = location.key;
    if (intent.newConversation) {
      startNewConversation();
      setQuestion("");
      saveChatDraft("");
    }
    if (intent.newsMode) setNewsMode(intent.newsMode);
    if (intent.question) {
      setQuestion(intent.question);
      saveChatDraft(intent.question);
    }
    navigate(".", { replace: true, state: null });
  }, [location.key, location.state, navigate, busy, remoteTurnPending]);

  useEffect(() => {
    if (!activeTurnId && !remoteTurnPending) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [activeTurnId, remoteTurnPending]);

  useEffect(() => {
    const newTurnAdded = turns.length > previousTurnCountRef.current;
    previousTurnCountRef.current = turns.length;
    if (!turns.length || !followsConversationEndRef.current) return;
    bottomRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
    if (newTurnAdded) followsConversationEndRef.current = true;
  }, [turns]);

  function updateTurn(id: string, update: (turn: ChatTurn) => ChatTurn) {
    setTurns((current) => current.map((turn) => turn.id === id ? update(turn) : turn));
  }

  function updateDraft(value: string) {
    setQuestion(value);
    saveChatDraft(value);
  }

  function selectConversation(id: string | null) {
    if (busy) return;
    if (id === selectedConversation) {
      setHistoryOpen(false);
      return;
    }
    saveSelectedConversationId(id);
    setSelectedConversation(id);
    setTurns([]);
    setSubmissionError(null);
    setHistoryActionError(null);
    setAsOf("");
    setSnapshotId("");
    setNewsMode("auto");
    setSelectedReport(null);
    settingsConversationRef.current = null;
    setHistoryOpen(false);
  }

  function startNewConversation() {
    if (busy) return;
    if (selectedConversation) {
      selectConversation(null);
      return;
    }
    setTurns([]);
    setSubmissionError(null);
    setAsOf("");
    setSnapshotId("");
    setNewsMode("auto");
    setSelectedReport(null);
    settingsConversationRef.current = null;
    setHistoryOpen(false);
  }

  async function handleAsk(
    queryText: string,
    { financialFollowup, retry = false, planFollowup, reportDocumentId }: {
      financialFollowup?: FinancialFollowup;
      retry?: boolean;
      planFollowup?: PlanFollowup;
      reportDocumentId?: string;
    } = {},
  ) {
    const prompt = queryText.trim();
    if (!prompt || activeTurnRef.current || preparingRef.current || restoringConversation || remoteTurnPending) return;
    const usePortfolioForTurn = usePortfolio && !financialFollowup && !planFollowup;
    if (usePortfolioForTurn && (!selectedAccount || portfolioAccounts.isFetching || portfolioAccounts.isError)) {
      setSubmissionError("Chọn tiểu khoản SSI trước khi gửi câu hỏi.");
      return;
    }
    const ownerVersion = conversationBrowserOwnerVersion();
    preparingRef.current = true;
    let conversationId = selectedConversation;
    setSubmissionError(null);
    try {
      if (!conversationId) {
        setPreparingConversation(true);
        const conversation = await conversationApi.create(usePortfolioForTurn ? "Hỏi về danh mục" : prompt);
        if (ownerVersion !== conversationBrowserOwnerVersion()) return;
        conversationId = conversation.id;
        saveSelectedConversationId(conversation.id);
        setSelectedConversation(conversation.id);
        setTurns([]);
        void queryClient.invalidateQueries({ queryKey: ["conversation-history"] });
      }
    } catch (cause) {
      if (ownerVersion !== conversationBrowserOwnerVersion()) return;
      if (!financialFollowup && !question.trim()) updateDraft(prompt);
      setSubmissionError(cause instanceof Error ? cause.message : "Không thể lưu cuộc trò chuyện.");
      return;
    } finally {
      preparingRef.current = false;
      setPreparingConversation(false);
    }
    if (!conversationId || ownerVersion !== conversationBrowserOwnerVersion()) return;

    const id = makeTurnId();
    const controller = new AbortController();
    const startedAt = Date.now();
    const turn: ChatTurn = {
      id, question: prompt, startedAt, status: "connecting", progress: [], progressAvailable: true,
      financialReply: Boolean(financialFollowup),
      reportDocumentId,
    };
    if (!turns.length) followsConversationEndRef.current = true;
    else {
      const distanceFromEnd = document.documentElement.scrollHeight - (window.scrollY + window.innerHeight);
      followsConversationEndRef.current = distanceFromEnd <= 260;
    }
    activeTurnRef.current = id;
    abortControllerRef.current = controller;
    setNow(startedAt);
    setActiveTurnId(id);
    setTurns((current) => [...current, turn]);
    let sawProgress = false;

    try {
      const response = await queryApi.askStream(
        prompt,
        {
          asOf: asOf ? new Date(asOf).toISOString() : undefined,
          snapshotId: snapshotId.trim() || undefined,
          newsMode: newsMode === "auto" ? undefined : newsMode,
        },
        {
          signal: controller.signal,
          conversationId,
          clientTurnId: id,
          financialFollowup,
          financialDocumentId: financialFollowup || planFollowup ? undefined : reportDocumentId,
          planFollowup,
          portfolioAccount: usePortfolioForTurn ? selectedAccount : undefined,
          financialNewQuestion: financialFollowup || planFollowup ? undefined : true,
          onProgress: (event) => {
            if (controller.signal.aborted || ownerVersion !== conversationBrowserOwnerVersion()) return;
            sawProgress = true;
            if (!retry && !financialFollowup && question.trim() === prompt) updateDraft("");
            updateTurn(id, (current) => ({ ...current, status: "processing", progress: [...current.progress, event] }));
          },
        },
      );
      if (controller.signal.aborted || ownerVersion !== conversationBrowserOwnerVersion()) return;
      if (!retry && !financialFollowup && question.trim() === prompt) updateDraft("");
      const savedResponse: QueryResponse = {
        ...response,
        conversation_id: response.conversation_id ?? conversationId,
        turn_id: response.turn_id ?? id,
      };
      updateTurn(id, (current) => ({
        ...current,
        status: savedResponse.status === "success" ? "success" : savedResponse.status === "error" ? "error" : "partial",
        finishedAt: Date.now(),
        response: savedResponse,
      }));
    } catch (cause) {
      if (ownerVersion !== conversationBrowserOwnerVersion()) return;
      const cancelled = controller.signal.aborted || (cause instanceof Error && cause.name === "AbortError");
      if (!financialFollowup && !cancelled && !sawProgress && !question.trim()) updateDraft(prompt);
      updateTurn(id, (current) => ({
        ...current,
        status: cancelled ? "cancelled" : "error",
        finishedAt: Date.now(),
        error: cancelled ? undefined : cause instanceof Error ? cause.message : "Không thể kết nối dịch vụ truy vấn.",
      }));
    } finally {
      if (activeTurnRef.current === id) {
        activeTurnRef.current = null;
        abortControllerRef.current = null;
        setActiveTurnId(null);
        setNow(Date.now());
      }
      if (ownerVersion === conversationBrowserOwnerVersion()) {
        void queryClient.invalidateQueries({ queryKey: ["conversation-history"] });
        void queryClient.invalidateQueries({ queryKey: ["conversation-history", "detail", conversationId] });
      }
    }
  }

  function cancelActive() {
    const id = activeTurnRef.current;
    if (!id) return;
    abortControllerRef.current?.abort();
    activeTurnRef.current = null;
    abortControllerRef.current = null;
    setActiveTurnId(null);
    const finishedAt = Date.now();
    updateTurn(id, (turn) => ({ ...turn, status: "cancelled", finishedAt }));
    setNow(finishedAt);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void handleAsk(question, { reportDocumentId: selectedReport?.document_id ?? undefined });
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void handleAsk(question, { reportDocumentId: selectedReport?.document_id ?? undefined });
    }
  }

  async function deleteConversation(id: string, title: string) {
    if (busy || !window.confirm(`Xóa cuộc trò chuyện “${title}” và câu trả lời đã lưu?`)) return;
    setHistoryActionError(null);
    try {
      await conversationApi.delete(id);
      if (selectedConversation === id) selectConversation(null);
      await queryClient.invalidateQueries({ queryKey: ["conversation-history"] });
    } catch (cause) {
      setHistoryActionError(cause instanceof Error ? cause.message : "Không thể xóa cuộc trò chuyện.");
    }
  }

  const savedConversations = history.data?.pages.flatMap((page) => page.conversations) ?? [];
  const composerBlocked = busy || remoteTurnPending || restoringConversation || (detail.isError && !detail.data);
  const portfolioBlocked = usePortfolio && (!selectedAccount || portfolioAccounts.isFetching || portfolioAccounts.isError);
  const quickPrompts = financialEnabled
    ? [...QUICK_PROMPTS.slice(0, -1), { label: "Xem số liệu báo cáo", question: "Tổng tài sản HPG cuối kỳ là bao nhiêu?", Icon: FileText }]
    : QUICK_PROMPTS;

  return (
    <main className={showingConversation ? "page-shell chat-page chat-workspace" : "page-shell chat-page chat-workspace is-empty"}>
      <header className={showingConversation ? "chat-workspace-heading" : "chat-workspace-heading is-empty"}>
        {showingConversation && (
          <div className="chat-heading-copy">
            <h1>Hỏi Astro Fi</h1>
          </div>
        )}
        <div className="chat-heading-tools">
          <div className="chat-workspace-actions">
            <button className="chat-history-button" type="button" onClick={() => { setHistoryActionError(null); setHistoryOpen(true); }} aria-haspopup="dialog">
              <History size={16} /><span>Lịch sử</span>
            </button>
            <button className="chat-new-button" type="button" onClick={startNewConversation} disabled={busy}>
              <Plus size={16} /><span>Cuộc trò chuyện mới</span>
            </button>
          </div>
        </div>
      </header>

      {submissionError && <div className="chat-submission-error" role="alert"><AlertCircle size={17} /><span>{submissionError}</span></div>}

      {restoringConversation ? (
        <section className="chat-restore-state" role="status" aria-live="polite">
          <LoaderCircle className="chat-spin" size={20} /><span>Đang khôi phục câu hỏi, câu trả lời và bằng chứng đã lưu…</span>
        </section>
      ) : detail.isError && !detail.data ? (
        <section className="chat-restore-state is-error" role="alert">
          <AlertCircle size={19} />
          <div>
            <strong>{isConversationNotFound(detail.error) ? "Không tìm thấy cuộc trò chuyện đã chọn" : "Chưa tải được cuộc trò chuyện"}</strong>
            <p>{detail.error instanceof Error ? detail.error.message : "Hãy thử tải lại lịch sử."}</p>
            <div className="chat-restore-actions">
              <button type="button" onClick={() => void detail.refetch()}><RefreshCw size={14} /> Thử lại</button>
            <button type="button" onClick={startNewConversation}>Cuộc trò chuyện mới</button>
            </div>
          </div>
        </section>
      ) : !hasConversation ? (
        <section className={`chat-welcome-card${selectedReport ? " is-report-selected" : ""}`} aria-labelledby="chat-welcome-title">
          <div className="chat-welcome-copy">
            <div className="chat-welcome-symbol chat-brand-avatar" aria-hidden="true">
              <img className="astro-fi-avatar" src="/brand/astro-fi-avatar-v1.png" alt="" />
            </div>
            <h1 id="chat-welcome-title">Bạn muốn tìm hiểu điều gì?</h1>
            <p className="muted">{financialEnabled ? "Hỏi về thị trường, tin tức và báo cáo tài chính." : "Hỏi về thị trường và tin tức."} Có thể kết hợp với danh mục SSI của bạn.</p>
          </div>
          {!selectedReport && <div className="chat-welcome-prompts">
            <div className="quick-prompts chat-quick-prompts">
              {(usePortfolio ? [
                { label: "Danh mục đang lời hay lỗ?", question: "Danh mục của mình đang lời hay lỗ?", Icon: PieChart },
                { label: "Mã có tỷ trọng lớn nhất", question: "Mã có tỷ trọng lớn nhất trong danh mục và giá đóng cửa phiên gần nhất là bao nhiêu?", Icon: TrendingUp },
              ] : quickPrompts).map(({ label, question: prompt, Icon }) => (
                <button key={label} type="button" className="prompt-chip" disabled={composerBlocked || portfolioBlocked} onClick={() => void handleAsk(prompt)}>
                  <Icon size={16} aria-hidden="true" /><span>{label}</span><ArrowRight size={14} aria-hidden="true" />
                </button>
              ))}
            </div>
          </div>}
        </section>
      ) : (
        <section className="chat-thread" aria-label="Cuộc trò chuyện">
          {detail.data?.turns_has_more && (
            <p className="chat-history-truncated" role="status">
              Đang hiển thị {detail.data.turns.length} lượt gần nhất trong tổng số {detail.data.turns_total} lượt đã lưu.
            </p>
          )}
          {turns.map((turn) => {
            const active = activeTurnId === turn.id;
            const financial = turn.response?.financial;
            const conversationId = turn.response?.conversation_id;
            const reportTitle = financial?.document_id ? financialCatalog.data?.documents.find((item) => item.document_id === financial.document_id)?.title : undefined;
            const sections = turn.response?.sections ?? [];
            const plannedUnavailable = !turn.response?.clarification && sections.every((section) => section.service === "financial")
              ? sections.flatMap(financialSectionSources).filter((source) => source.status === "temporarily_unavailable") : [];
            const retrySource = financial ?? (plannedUnavailable.length === 1 ? plannedUnavailable[0] : undefined);
            let retry: FinancialRetry | undefined;
            if (turn.id === latestTurn?.id && retrySource?.status === "temporarily_unavailable") {
              const followup = retrySource.retry_followup;
              const restartId = retrySource.restart_from_turn_id;
              if (restartId) {
                const original = turns.find((prior) => (financial || prior.response?.sections?.every((section) => section.service === "financial"))
                  && responseFinancialSources(prior.response).some((source) => source.turn_id === restartId));
                if (original) retry = {
                  label: "Hỏi lại câu gốc",
                  submit: () => void handleAsk(original.question, { retry: true, reportDocumentId: original.reportDocumentId }),
                };
              } else if ((!followup && (financial || !turn.financialReply))
                || (financial && followup && pendingClarification && previousFinancial?.turn_id === followup.turn_id && previousFinancial.revision === followup.revision)) {
                retry = {
                  label: "Thử lại",
                  submit: () => void handleAsk(turn.question, { financialFollowup: followup, retry: true, reportDocumentId: turn.reportDocumentId }),
                };
              }
            }
            return (
              <article className="chat-turn" key={turn.id}>
                <div className="chat-user-row">
                  <div className="chat-user-message">
                    <span>Bạn</span>
                    <p>{turn.question}</p>
                  </div>
                  <div className="chat-user-avatar" aria-hidden="true"><UserRound size={17} /></div>
                </div>
                <div className="chat-assistant-row">
                  <div className="chat-assistant-avatar chat-assistant-avatar-large" aria-hidden="true"><img className="astro-fi-avatar" src="/brand/astro-fi-avatar-v1.png" alt="" /></div>
                  <div className="chat-assistant-content">
                    <ProgressPanel turn={turn} now={now} active={active} onCancel={cancelActive} />
                    {turn.response?.portfolio?.insight && (
                      <section className="chat-answer" aria-label="Phân tích theo danh mục">
                        <h3 className="chat-answer-kicker">Phân tích theo danh mục</h3>
                        <MarkdownAnswer text={turn.response.portfolio.insight} />
                      </section>
                    )}
                    {turn.response?.portfolio && (
                      <section className="chat-answer chat-portfolio-answer" aria-label="Danh mục của tôi">
                        <h3 className="chat-answer-kicker"><PieChart size={16} aria-hidden="true" /> Danh mục của tôi</h3>
                        <MarkdownAnswer text={turn.response.portfolio.answer} />
                        {turn.response.portfolio.source && (
                          <p className="muted">
                            {turn.response.portfolio.source === "live" ? "Dữ liệu từ SSI Trading" : "Phiên SSI đã hết hạn. Đang dùng bản lưu"}
                            {turn.response.portfolio.as_of && " · " + new Intl.DateTimeFormat("vi-VN", {
                              dateStyle: "short", timeStyle: "short", timeZone: "Asia/Ho_Chi_Minh",
                            }).format(new Date(turn.response.portfolio.as_of))}
                            {turn.response.portfolio.source === "saved" && <> · <Link to="/connections">Kết nối lại SSI</Link></>}
                          </p>
                        )}
                        {turn.response.portfolio.notice && <p className="muted">{turn.response.portfolio.notice}</p>}
                        {turn.response.portfolio.model && turn.response.portfolio.plan && (
                          <p className="muted">
                            Kế hoạch do {turn.response.portfolio.model} lập
                            {turn.response.portfolio.plan.news_days > 0
                              && ` · tra tin ${turn.response.portfolio.plan.news_days} ngày`}
                            {turn.response.portfolio.plan.market_metric && " · tra dữ liệu thị trường"}
                            {turn.response.portfolio.plan.financial_metric && " · tra báo cáo tài chính"}
                          </p>
                        )}
                      </section>
                    )}
                    {turn.response?.portfolio?.news && <PortfolioNews news={turn.response.portfolio.news} />}
                    {turn.response && (turn.response.sections?.length || turn.response.clarification || turn.response.synthesis?.answer
                      || (!financial && plannerFailureIssue(turn.response))) ? <PlanQueryResult
                      result={{ ...turn.response!, turn_id: turn.response!.turn_id ?? turn.id }}
                      question={turn.question}
                      current={latestCompletedTurn?.id === turn.id && latestTurn?.id === turn.id}
                      disabled={composerBlocked}
                      documents={financialCatalog.data?.documents}
                      onFinancialReply={(text, followup) => void handleAsk(text, { financialFollowup: followup })}
                      onPlanReply={(text, followup) => void handleAsk(text, { planFollowup: followup })}
                      onFinancialAlternative={(text) => void handleAsk(text)}
                      financialRetry={(source) => source === retrySource ? retry : undefined}
                    /> : financial && conversationId ? (
                      <FinancialReportResult
                        result={financial}
                        conversationId={conversationId}
                        reportTitle={reportTitle}
                        pending={pendingClarification === turn.id}
                        disabled={composerBlocked}
                        onReply={(text, followup) => void handleAsk(text, { financialFollowup: followup })}
                        retry={retry}
                      />
                    ) : turn.response && !turn.response.portfolio && <AssistantAnswer result={turn.response} question={turn.question} />}
                    {(turn.status === "error" || turn.status === "cancelled") && !turn.response && (
                      <div className="chat-failure-card" role="alert">
                        <XCircle size={17} />
                        <div>
                          <strong>{turn.status === "cancelled" ? "Yêu cầu đã dừng" : "Không thể hoàn thành yêu cầu"}</strong>
                          <p>{queryProgressLabel(turn.error || (turn.status === "cancelled" ? "Yêu cầu đã được dừng ở giao diện. Bạn có thể gửi lại câu hỏi." : "Dịch vụ truy vấn gặp sự cố. Câu hỏi vẫn được giữ lại để bạn có thể thử lại."))}</p>
                          {!turn.financialReply && question.trim() !== turn.question.trim() && <button type="button" onClick={() => updateDraft(turn.question)}>Đưa câu hỏi về ô nhập</button>}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              </article>
            );
          })}
          <div ref={bottomRef} className="chat-thread-anchor" />
        </section>
      )}

      <form className="chat-composer" onSubmit={submit}>
        <label className="chat-composer-label" htmlFor="chat-question">Câu hỏi của bạn</label>
        {selectedReport && (
          <div className="chat-report-selected">
            <span><FileText size={15} aria-hidden="true" /> <span id="chat-selected-report">Đang hỏi về <strong>{selectedReport.title}</strong></span></span>
            <button type="button" disabled={composerBlocked} onClick={() => {
              setSelectedReport(null);
              composerRef.current?.focus();
            }}>Bỏ chọn</button>
          </div>
        )}
        <textarea
          ref={composerRef}
          id="chat-question"
          aria-describedby={selectedReport ? "chat-selected-report" : undefined}
          value={question}
          onChange={(event) => updateDraft(event.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={usePortfolio ? "Hỏi về danh mục hoặc đối chiếu với dữ liệu thị trường…" : selectedReport ? "Nhập câu hỏi về báo cáo đã chọn…" : "Nhập câu hỏi về thị trường…"}
          rows={2}
          disabled={composerBlocked}
        />
        <div className="chat-composer-toolbar">
          {financialCatalog.data?.enabled !== false && (
            <button
              ref={reportCatalogTriggerRef}
              className="chat-report-catalog-trigger"
              type="button"
              aria-haspopup="dialog"
              disabled={composerBlocked}
              onClick={() => {
                setFocusComposerAfterCatalog(false);
                setReportCatalogOpen(true);
                void financialCatalog.refetch({ cancelRefetch: false });
              }}
            ><FileText size={15} aria-hidden="true" /> Báo cáo đang có</button>
          )}
          {auth.user ? (
            <button ref={portfolioToggleRef} className="chat-report-catalog-trigger chat-portfolio-toggle" type="button"
              aria-pressed={usePortfolio} disabled={composerBlocked || checkingPortfolioConsent}
              onClick={() => void togglePortfolio()}>
              <PieChart size={15} aria-hidden="true" /> Dùng danh mục của tôi
            </button>
          ) : auth.enabled && (
            <Link className="chat-report-catalog-trigger chat-portfolio-toggle" to="/login?next=%2Fchat">
              <PieChart size={15} aria-hidden="true" /> Dùng danh mục của tôi
            </Link>
          )}
          <span className="chat-composer-hint"><kbd>Enter</kbd> gửi · <kbd>Shift + Enter</kbd> xuống dòng</span>
          {activeTurnId ? (
            <button className="chat-send-button chat-stop-button" type="button" onClick={cancelActive}>
              <CircleStop size={16} /><span>Dừng</span>
            </button>
          ) : preparingConversation ? (
            <button className="chat-send-button chat-stop-button" type="button" disabled>
              <LoaderCircle className="chat-spin" size={16} /><span>Đang lưu…</span>
            </button>
          ) : remoteTurnPending ? (
            <button className="chat-send-button chat-stop-button" type="button" disabled>
              <LoaderCircle className="chat-spin" size={16} /><span>Máy chủ đang xử lý</span>
            </button>
          ) : (
            <button className="chat-send-button" type="submit" disabled={!question.trim() || composerBlocked || portfolioBlocked} aria-label="Gửi câu hỏi">
              <span>Gửi câu hỏi</span><Send size={15} />
            </button>
          )}
        </div>
        {usePortfolio && (
          <div className="chat-portfolio-settings">
            {portfolioAccounts.isFetching ? <span role="status">Đang tải tiểu khoản SSI…</span>
              : portfolioAccounts.isError ? (
                <><span role="alert">Chưa tải được tiểu khoản SSI.</span>
                  <button type="button" className="chat-history-button" onClick={() => void portfolioAccounts.refetch()}>Thử lại</button>
                  <Link to="/connections">Kết nối SSI</Link></>
              ) : availableAccounts.length ? (
                <><label htmlFor="chat-portfolio-account">Tiểu khoản SSI</label>
                  <select id="chat-portfolio-account" value={selectedAccount ?? ""} disabled={composerBlocked}
                    onChange={(event) => setChosenAccount(event.target.value)}>
                    <option value="" disabled>Chọn tiểu khoản</option>
                    {availableAccounts.map((account) => (
                      <option key={account.account_no} value={account.account_no}>
                        {account.account_type?.toUpperCase() === "CASH" ? "Cash" : account.account_type?.toUpperCase() === "MARGIN" ? "Margin" : "Tiểu khoản"} •••{account.account_no.slice(-3)}
                      </option>
                    ))}
                  </select>
                  {portfolioAccounts.data?.source === "saved" && <span>Dùng bản lưu SSI</span>}</>
              ) : <><span>Chưa có dữ liệu danh mục.</span><Link to="/connections">Kết nối SSI</Link></>}
            <button type="button" className="chat-history-button"
              disabled={composerBlocked || checkingPortfolioConsent}
              onClick={() => void savePortfolioConsent(false)}>Thu hồi quyền chia sẻ với AI</button>
          </div>
        )}
      </form>
      <AccessibleDialog open={Boolean(auth.user && portfolioConsentOwner === auth.user.id)}
        title="Cho phép Gemini phân tích danh mục?"
        description="Astro Fi sẽ gửi mã cổ phiếu đang nắm và tỷ trọng khi cần để Gemini trả lời câu hỏi."
        returnFocusRef={portfolioToggleRef} dismissible={!checkingPortfolioConsent}
        onClose={() => setPortfolioConsentOwner(null)}>
        <div className="chat-portfolio-consent">
          <p>Số tài khoản, số dư, số lượng và giá vốn được xử lý tại Astro Fi.</p>
          <p>Lựa chọn được lưu trên tài khoản và áp dụng cả với bot Telegram đã liên kết. Bạn có thể thu hồi quyền trong Chat.</p>
          {portfolioConsentError && <p role="alert">{portfolioConsentError}</p>}
          <div className="chat-workspace-actions">
            <button type="button" className="chat-history-button" disabled={checkingPortfolioConsent}
              onClick={() => setPortfolioConsentOwner(null)}>Không đồng ý</button>
            <button type="button" className="chat-new-button" disabled={checkingPortfolioConsent}
              onClick={() => void savePortfolioConsent(true)}>Đồng ý</button>
          </div>
        </div>
      </AccessibleDialog>
      <p className="chat-disclaimer">Kết quả nghiên cứu có thể chưa đầy đủ; hãy mở bằng chứng để kiểm tra nguồn và thời điểm.</p>

      <FinancialReportCatalogDialog
        open={reportCatalogOpen}
        onClose={() => setReportCatalogOpen(false)}
        returnFocusRef={focusComposerAfterCatalog ? composerRef : reportCatalogTriggerRef}
        catalog={financialCatalog.data}
        loading={financialCatalog.isPending}
        refreshing={financialCatalog.isFetching}
        failed={financialCatalog.isError}
        onReload={() => void financialCatalog.refetch()}
        activeId={selectedReport?.document_id ?? undefined}
        onSelect={(report) => {
          setSelectedReport(report);
          setFocusComposerAfterCatalog(true);
          setReportCatalogOpen(false);
        }}
      />

      <AccessibleDialog
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        title="Lịch sử trò chuyện"
        description="Các câu hỏi và câu trả lời đã lưu trên máy chủ, gắn với trình duyệt này."
        variant="drawer"
        className="chat-history-drawer"
      >
        <div className="chat-history-content">
          <button type="button" className="chat-history-new" onClick={startNewConversation} disabled={busy}>
            <Plus size={16} /> Cuộc trò chuyện mới
          </button>
          {historyActionError && <p className="chat-history-error" role="alert">{historyActionError}</p>}
          {history.isPending && <p className="chat-history-state" role="status"><LoaderCircle className="chat-spin" size={16} /> Đang tải lịch sử…</p>}
          {history.isError && (
            <div className="chat-history-error" role="alert">
              <span>{history.error instanceof Error ? history.error.message : "Không thể tải lịch sử trò chuyện."}</span>
              <button type="button" onClick={() => void history.refetch()}><RefreshCw size={14} /> Thử lại</button>
            </div>
          )}
          {!history.isPending && !history.isError && savedConversations.length === 0 && (
            <div className="chat-history-empty"><History size={20} /><strong>Chưa có cuộc trò chuyện nào</strong><span>Câu hỏi đầu tiên sẽ được lưu tại đây.</span></div>
          )}
          {savedConversations.length > 0 && (
            <ul className="chat-history-list">
              {savedConversations.map((conversation) => (
                <li key={conversation.id} className={selectedConversation === conversation.id ? "is-selected" : undefined}>
                  <button
                    type="button"
                    className="chat-history-item"
                    onClick={() => selectConversation(conversation.id)}
                    disabled={busy}
                    aria-current={selectedConversation === conversation.id ? "page" : undefined}
                  >
                    <span className="chat-history-item-title" title={conversation.title}>{conversation.title}</span>
                    <span className="chat-history-item-date">Cập nhật {conversationDate(conversation.updated_at)}</span>
                  </button>
                  <button
                    type="button"
                    className="chat-history-delete"
                    onClick={() => void deleteConversation(conversation.id, conversation.title)}
                    disabled={busy}
                    aria-label={`Xóa cuộc trò chuyện ${conversation.title}`}
                    title="Xóa cuộc trò chuyện"
                  ><Trash2 size={15} /></button>
                </li>
              ))}
            </ul>
          )}
          {history.hasNextPage && (
            <button type="button" className="chat-history-more" onClick={() => void history.fetchNextPage()} disabled={history.isFetchingNextPage}>
              {history.isFetchingNextPage ? <><LoaderCircle className="chat-spin" size={15} /> Đang tải thêm…</> : "Tải cuộc trò chuyện cũ hơn"}
            </button>
          )}
          {busy && <p className="chat-history-locked" role="status">Dừng lượt đang chạy trước khi chuyển hoặc xóa cuộc trò chuyện.</p>}
        </div>
      </AccessibleDialog>
    </main>
  );
}
