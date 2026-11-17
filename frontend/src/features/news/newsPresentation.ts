import type { NewsEvidence, QueryClaim } from "../../types/api";

export type FinalSynthesisMode = {
  label: string;
  description: string;
  tone: "neutral" | "warning";
};

const successfulSynthesisMarkers = new Set([
  "news_final_synthesis_rules",
  "news_final_synthesis_llm",
  "news_synthesis_cache_hit",
]);

const allSynthesisMarkers = new Set([
  ...successfulSynthesisMarkers,
  "news_final_synthesis_unavailable",
  "news_final_synthesis_rejected",
]);

const processingMarkers = new Set([
  ...allSynthesisMarkers,
  "news_synthesis_budget",
  "news_synthesis_cache_unavailable",
  "news_semantic_model_unavailable_using_bm25",
  "news_llm_ranking_unavailable_using_saved_evidence",
  "news_planner_fallback",
  "news_route_corrected_from_literal",
  "ai_query_planner_fallback",
  "fixture_mode",
  "rule_router",
  "no_provider_called",
]);

function isProcessingMarker(warning: string): boolean {
  return processingMarkers.has(warning) || warning.startsWith("news_synthesis_rejected_");
}

/** Main chat keeps limitations on the evidence, not implementation-stage notices. */
export function chatWarnings(warnings: string[]): string[] {
  return warnings.filter((warning) => !isProcessingMarker(warning));
}

/** Keep the original diagnostic codes available in the expandable details. */
export function processingWarnings(warnings: string[]): string[] {
  return [...new Set(warnings.filter(isProcessingMarker))];
}

const newsRetrievalDiagnostics = new Set([
  "news_discovery_unavailable",
  "publication_time_unknown_excluded",
  "query_section_source_limited",
  "No relevant RSS or search discoveries were available.",
]);

function isNewsRetrievalDiagnostic(warning: string): boolean {
  return newsRetrievalDiagnostics.has(warning)
    || /^RSS discovery failed for .+\.$/.test(warning)
    || /^SearxNG discovery failed for .+\.$/.test(warning)
    || warning.startsWith("Article retrieval failed")
    || warning.startsWith("News collection reached")
    || warning.startsWith("Some articles have no verified publisher publication date;");
}

/** Discovery problems are diagnostic; the answer states any material freshness gap. */
export function newsProcessingWarnings(warnings: string[]): string[] {
  return [...new Set(warnings.filter((warning) => isProcessingMarker(warning) || isNewsRetrievalDiagnostic(warning)))];
}

/** Keep concrete gaps visible without repeating limits already stated beside the answer. */
export function newsAnswerWarnings(warnings: string[], answer: string): string[] {
  const statesMissingEvidence = /chưa (?:xác nhận|xác minh|tìm|có|đủ)|không tìm thấy|thiếu (?:nguồn|bằng chứng)/iu.test(answer);
  const statesConflict = /mâu thuẫn|chưa đủ căn cứ chọn/iu.test(answer);
  return chatWarnings(warnings).filter((warning) => {
    if (isNewsRetrievalDiagnostic(warning)) return false;
    if (statesMissingEvidence && ["news_answer_coverage_incomplete", "no_citable_news_evidence"].includes(warning)) return false;
    if (statesConflict && ["news_source_conflict_detected", "independent_sources_conflict_on_linked_event"].includes(warning)) return false;
    return true;
  });
}

const legacyNewsPrefixes = new Map([
  ["**Nguồn: dữ liệu tại mốc đã chọn.** Lượt này không tìm web; chỉ dùng phiên bản nguồn đã có tại thời điểm phân tích.", "Dữ liệu tại mốc bạn chọn; không tìm thêm trên web."],
  ["**Nguồn: kho đã lưu.** Lượt này không tìm thêm bài trên web.", "Theo tin đã lưu trong kho; không tìm thêm trên web."],
  ["**Nguồn: cập nhật web chưa thực hiện được.** Mình tiếp tục dùng nguồn đã lưu; chưa thể kết luận có hay không có tin mới trên web.", "Chưa cập nhật được tin trên web; kết quả dựa trên kho đã lưu."],
  ["**Nguồn: đã thử cập nhật web, nhưng kiểm tra chưa đầy đủ.** Một số nguồn hoặc nội dung chưa đọc được; các nguồn dùng được vẫn được giữ để trả lời.", "Một số nguồn chưa đọc được; kết quả dựa trên các nguồn đã dẫn."],
  ["**Nguồn: đã cập nhật web và đối chiếu kho.** Kết quả trong phạm vi các nguồn và thời gian đã kiểm, không phải toàn bộ tin trên web.", ""],
  ["Các bài được dẫn bên dưới đều đã có trong kho trước lượt này.", ""],
  ["**Đang đối chiếu thông tin bạn nêu.** Các đoạn bên dưới liên quan đến chủ thể và diễn biến được hỏi.", ""],
  ["Số tiền bạn nhớ là chi tiết cần kiểm chứng; không tự coi đó là tiền doanh nghiệp thực chi, mất vốn hóa hay tài sản cá nhân.", "Chưa xác minh được số tiền bạn nêu."],
  ["**Cách tổng hợp:** Mô hình đang gián đoạn; mình trình bày phần bằng chứng đã kiểm bằng phản hồi dự phòng theo nguồn.", ""],
  ["**Cách tổng hợp:** Bản tổng hợp AI chưa đạt kiểm tra bằng chứng; phần trả lời dưới đây dùng phản hồi dự phòng theo nguồn đã kiểm.", ""],
  ["**Cách tổng hợp:** Khối nguồn vượt ngân sách tổng hợp AI; mình giữ phản hồi dự phòng theo bằng chứng đã kiểm.", ""],
  ["**Cách tổng hợp:** Theo nguồn và quy tắc đã kiểm; không dùng tổng hợp AI.", ""],
]);

/** Compact only the known generated preamble in saved answers; leave body and stored data intact. */
export function compactLegacyNewsAnswer(answer: string): string {
  const paragraphs = answer.split(/\r?\n[\t ]*\r?\n/);
  const prefix: string[] = [];
  let index = 0;
  for (; index < paragraphs.length; index += 1) {
    const paragraph = (paragraphs[index] ?? "").trim();
    const replacement = legacyNewsPrefixes.get(paragraph);
    if (replacement !== undefined) {
      if (replacement) prefix.push(replacement);
    } else if (/^Có \d+ phiên bản bài được dẫn vừa thu nhận trong lượt này\.$/u.test(paragraph)) {
      // This is ingestion metadata, not evidence of a newly published event.
    } else if (/^Mình hiểu tên bạn nhập là \*\*[^*\n]+\*\*\.$/u.test(paragraph)) {
      prefix.push(paragraph);
    } else {
      break;
    }
  }
  return index ? [...prefix, ...paragraphs.slice(index)].join("\n\n") : answer;
}

/** Older answers emitted a provider notice even for a fully sourced historical question. */
export function newsAnswerText(answer: string, question: string, claims: QueryClaim[], warnings: string[]): string {
  const compact = compactLegacyNewsAnswer(answer);
  const asksFreshness = /mới|hiện tại|hôm nay|hôm qua|gần đây|vừa|cập nhật|đến nay|đến giờ|(?:\d+|hai|ba)\s*(?:giờ|ngày)\s*(?:qua|gần)|latest|recent|today/iu.test(question);
  const historical = /\b20\d{2}\b/u.test(question) && !asksFreshness;
  const incomplete = warnings.some((warning) => [
    "news_answer_coverage_incomplete", "no_citable_news_evidence", "news_source_conflict_detected",
    "independent_sources_conflict_on_linked_event", "ai_query_planner_partial_fallback",
  ].includes(warning));
  if (!historical || !claims.some((claim) => claim.evidence?.length || claim.source_url) || incomplete) return compact;
  const paragraphs = compact.split(/\r?\n[\t ]*\r?\n/);
  if ([
    "Một số nguồn chưa đọc được; kết quả dựa trên các nguồn đã dẫn.",
    "Chưa cập nhật được tin trên web; kết quả dựa trên kho đã lưu.",
  ].includes(paragraphs[0] ?? "")) {
    return paragraphs.slice(1).join("\n\n");
  }
  return compact;
}

export function nonSynthesisWarnings(warnings: string[]): string[] {
  return warnings.filter((warning) => !successfulSynthesisMarkers.has(warning));
}

export function warningsWithoutSynthesisMarkers(warnings: string[]): string[] {
  return warnings.filter((warning) => !allSynthesisMarkers.has(warning));
}

export function hasSimulatedMarketClaims(claims: QueryClaim[]): boolean {
  return claims.some((claim) => claim.source === "fixture");
}

export function finalSynthesisMode(warnings: string[]): FinalSynthesisMode | null {
  if (warnings.includes("news_final_synthesis_rejected")) {
    return {
      label: "Chưa đạt kiểm tra tổng hợp",
      description: "Giữ nguyên phần trả lời và bằng chứng để bạn tự đối chiếu.",
      tone: "warning",
    };
  }
  if (warnings.includes("news_final_synthesis_unavailable")) {
    return {
      label: "Tổng hợp cuối chưa khả dụng",
      description: "Kết quả hiển thị theo phần xử lý dự phòng của hệ thống.",
      tone: "warning",
    };
  }
  if (warnings.includes("news_synthesis_cache_hit")) {
    return {
      label: "Dùng lại bản tổng hợp đã lưu",
      description: "Bản tổng hợp cuối được phục vụ từ bộ nhớ đệm.",
      tone: "neutral",
    };
  }
  if (warnings.includes("news_final_synthesis_llm")) {
    return {
      label: "Tổng hợp cuối bằng mô hình ngôn ngữ",
      description: "Các nhận định vẫn gắn với bằng chứng nguồn bên dưới.",
      tone: "neutral",
    };
  }
  if (warnings.includes("news_final_synthesis_rules")) {
    return {
      label: "Tổng hợp cuối theo quy tắc",
      description: "Các nhận định vẫn gắn với bằng chứng nguồn bên dưới.",
      tone: "neutral",
    };
  }
  return null;
}

function normalizedUrl(value?: string | null): string | null {
  try {
    const url = new URL(value ?? "");
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    url.hash = "";
    if (url.pathname.length > 1) url.pathname = url.pathname.replace(/\/+$/, "");
    return url.href;
  } catch {
    return null;
  }
}

function articleKey(evidence: NewsEvidence): string | null {
  const documentId = evidence.source_document_id?.trim();
  if (documentId && !documentId.toLowerCase().startsWith("market:")) return `doc:${documentId}`;
  const url = normalizedUrl(evidence.canonical_url ?? evidence.url ?? evidence.source_url);
  if (url) return `url:${url}`;
  const hash = evidence.content_hash ?? evidence.source_hash;
  return hash?.trim() ? `hash:${hash.trim()}` : null;
}

function sourceKey(evidence: NewsEvidence): string | null {
  const url = normalizedUrl(evidence.canonical_url ?? evidence.url ?? evidence.source_url);
  if (url) return `host:${new URL(url).hostname.toLowerCase()}`;
  const source = evidence.source?.trim().toLocaleLowerCase("vi-VN");
  return source ? `name:${source}` : null;
}

export function uniqueNewsCounts(claims: QueryClaim[]): { articles: number; sources: number } {
  const articles = new Set<string>();
  const sources = new Set<string>();

  for (const claim of claims) {
    if (claim.claim_type === "market_metric" || claim.claim_type?.startsWith("market_")) continue;
    const evidenceList = claim.evidence ?? [];
    for (const evidence of evidenceList) {
      if (evidence.source_type?.toLowerCase().includes("market")) continue;
      const article = articleKey(evidence);
      const source = sourceKey(evidence);
      if (article) articles.add(article);
      if (source) sources.add(source);
    }
    if (evidenceList.length === 0 && claim.source_url) {
      const url = normalizedUrl(claim.source_url);
      if (url) {
        articles.add(`url:${url}`);
        sources.add(`host:${new URL(url).hostname.toLowerCase()}`);
      } else if (claim.source?.trim()) {
        articles.add(`claim:${claim.source.trim().toLocaleLowerCase("vi-VN")}`);
        sources.add(`name:${claim.source.trim().toLocaleLowerCase("vi-VN")}`);
      }
    }
  }

  return { articles: articles.size, sources: sources.size };
}
