import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";

import { queryApi } from "../../api/queryApi";

export function EvidencePage() {
  const { traceId = "" } = useParams();
  const trace = useQuery({
    queryKey: ["trace", traceId],
    queryFn: () => queryApi.trace(traceId),
    enabled: Boolean(traceId),
  });

  if (trace.isLoading) return <main className="page-shell"><p>Đang tải bằng chứng...</p></main>;
  if (trace.isError || !trace.data) {
    return <main className="page-shell"><h1>Không tìm thấy trace</h1><Link to="/chat">Quay lại Chat</Link></main>;
  }

  const result = trace.data;
  return (
    <main className="page-shell">
      <p className="eyebrow">Evidence</p>
      <h1>Chi tiết bằng chứng</h1>
      <p className="muted">Trace: {result.trace_id}</p>
      <section className="evidence-list" aria-label="Claims">
        {result.claims.length === 0 ? <p>Chưa có claim được hỗ trợ.</p> : result.claims.map((claim, index) => (
          <article className="evidence-item" key={claim.id ?? index}>
            <strong>{claim.ticker ?? "N/A"} · {claim.metric ?? "metric"}</strong>
            <p>Giá trị: {String(claim.value ?? "N/A")}</p>
            <p className="muted">Nguồn: {claim.source ?? "N/A"} · Có hiệu lực: {claim.available_at ?? "N/A"}</p>
          </article>
        ))}
      </section>
      <p className="muted">Dataset snapshot: {result.dataset_snapshot_id}</p>
      {result.warnings.length > 0 && <p className="muted">Cảnh báo: {result.warnings.join(", ")}</p>}
    </main>
  );
}
