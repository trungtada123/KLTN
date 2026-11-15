import type { QueryClaim } from "../../types/api";

export function safeSourceUrl(value?: string | null): string | undefined {
  try {
    const url = new URL(value ?? "");
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password
      ? url.href : undefined;
  } catch { return undefined; }
}

export function evidenceTime(value?: string | null): string {
  if (!value) return "Chưa xác minh thời gian";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Chưa xác minh thời gian" : new Intl.DateTimeFormat(
    "vi-VN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Ho_Chi_Minh" },
  ).format(date);
}

export function verificationLabel(status?: string): string {
  return ({ confirmed: "Được nguồn chính thức xác nhận", supported: "Có bằng chứng hỗ trợ", reported: "Theo nguồn đưa tin",
    disputed: "Nguồn có mâu thuẫn", insufficient: "Chưa đủ bằng chứng", insufficient_evidence: "Chưa đủ bằng chứng",
    hypothesis: "Giả thuyết có điều kiện", unverified: "Chưa đối chiếu" } as Record<string, string>)[status ?? ""]
    ?? "Chưa ghi mức xác minh";
}

export function ClaimEvidence({ claim }: { claim: QueryClaim }) {
  const url = safeSourceUrl(claim.source_url);
  const isHypothesis = ["impact_hypothesis", "hypothesis"].includes(claim.claim_type ?? "");
  const evidence = claim.evidence ?? [];
  return <article className="claim-card">
    <div style={{ display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
      <strong>{claim.ticker ?? ""}{claim.ticker ? " — " : ""}{claim.metric ?? (isHypothesis ? "Cơ chế ảnh hưởng" : "Thông tin nguồn")}</strong>
      <span className="status-pill">{isHypothesis ? "Giả thuyết có điều kiện" : verificationLabel(claim.support_status)}</span>
    </div>
    <p>{claim.statement ?? (claim.value === undefined ? "Chưa có nội dung nhận định" :
      typeof claim.value === "object" ? JSON.stringify(claim.value) : `Giá trị: ${String(claim.value)}`)}</p>
    <small>{url ? <a href={url} target="_blank" rel="noopener noreferrer">{claim.source ?? "Mở nguồn gốc"}</a> : claim.source ?? "Chưa ghi nguồn"}</small>
    {claim.published_at && <small>Đăng: {evidenceTime(claim.published_at)}</small>}
    {claim.available_at && <small>FinAgent có bằng chứng từ: {evidenceTime(claim.available_at)}</small>}
    {claim.effective_from && <small>Hiệu lực từ: {evidenceTime(claim.effective_from)}{claim.effective_to ? ` đến ${evidenceTime(claim.effective_to)}` : " (chưa xác minh ngày kết thúc)"}</small>}
    {evidence.map((span, index) => {
      const source = safeSourceUrl(span.url ?? span.source_url ?? span.canonical_url);
      return <details key={`${span.source_document_id ?? index}-${index}`}>
        <summary>Bằng chứng {index + 1}: {span.source ?? claim.source ?? "Nguồn"}</summary>
        {span.quote && <blockquote style={{ whiteSpace: "pre-wrap" }}>{span.quote}</blockquote>}
        {source && <a href={source} target="_blank" rel="noopener noreferrer">Đọc bài gốc</a>}
        <p className="muted">Ngày công bố: {evidenceTime(span.published_at)} · Thu thập: {evidenceTime(span.available_at)}</p>
      </details>;
    })}
    {isHypothesis && <small>Đây là diễn giải có điều kiện, chưa chứng minh mức tác động hoặc quan hệ nhân quả với giá.</small>}
  </article>;
}
