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
