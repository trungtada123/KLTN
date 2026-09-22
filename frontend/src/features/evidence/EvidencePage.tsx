import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import {
  ShieldCheck,
  ArrowLeft,
  Database,
  Clock,
  CheckCircle2,
  AlertCircle,
  Layers
} from "lucide-react";

import { queryApi } from "../../api/queryApi";

export function EvidencePage() {
  const { traceId = "" } = useParams();
  const trace = useQuery({
    queryKey: ["trace", traceId],
    queryFn: () => queryApi.trace(traceId),
    enabled: Boolean(traceId),
  });

  if (trace.isLoading) {
    return (
      <main className="page-shell evidence-page">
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
      <main className="page-shell evidence-page">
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

  return (
    <main className="page-shell evidence-page">
      <div style={{ marginBottom: 16 }}>
        <Link
          to="/chat"
          className="secondary-button"
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            padding: "6px 12px",
            borderRadius: "8px",
            fontSize: "0.8rem",
          }}
        >
          <ArrowLeft size={14} /> Quay lại Chat AI
        </Link>
      </div>

      <div className="page-heading">
        <div>
          <h1>Chi tiết Bằng chứng</h1>
          <p className="muted">
            Trace ID: <code>{result.trace_id}</code>
          </p>
        </div>
        <span className="status-pill">
          <CheckCircle2 size={14} /> Dữ liệu đã đối soát SSI
        </span>
      </div>

      <div className="notice" style={{ marginBottom: 24 }}>
        <Database size={16} />
        <span>
          <strong>Dataset Snapshot ID:</strong> <code>{result.dataset_snapshot_id}</code>. Nguồn dữ liệu đã được khóa tại thời điểm truy vấn (point-in-time frozen).
        </span>
      </div>

      <section className="panel" aria-label="Claims">
        <div className="panel-heading">
          <h2>
            <Layers size={18} color="var(--brand)" /> Danh sách các Khẳng định Dữ liệu (Claims)
          </h2>
          <span className="muted" style={{ fontSize: "0.82rem" }}>
            {result.claims.length} khẳng định được kiểm chứng
          </span>
        </div>

        <div className="claim-list">
          {result.claims.length === 0 ? (
            <p className="muted" style={{ padding: "20px 0", textAlign: "center" }}>
              Chưa có claim nào được ghi nhận cho phiên này.
            </p>
          ) : (
            result.claims.map((claim, index) => (
              <article className="claim-card" key={claim.id ?? index}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <strong style={{ fontSize: "1rem" }}>
                    {claim.ticker ? (
                      <Link className="ticker-link" to={`/asset/${claim.ticker}`}>
                        {claim.ticker}
                      </Link>
                    ) : (
                      "N/A"
                    )}{" "}
                    — <span style={{ color: "var(--ink)" }}>{claim.metric ?? "metric"}</span>
                  </strong>
                  <span
                    className="brand-tagline"
                    style={{ fontSize: "0.72rem" }}
                  >
                    {claim.source ?? "SSI FCData"}
                  </span>
                </div>

                <p style={{ margin: "6px 0", fontSize: "0.95rem", color: "var(--ink-secondary)" }}>
                  Giá trị xác nhận: <strong>{String(claim.value ?? "N/A")}</strong>
                </p>

                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 6,
                    fontSize: "0.75rem",
                    color: "var(--muted)",
                  }}
                >
                  <Clock size={12} />
                  <span>Có hiệu lực tại thời điểm: {claim.available_at ?? "N/A"}</span>
                </div>
              </article>
            ))
          )}
        </div>
      </section>

      {result.warnings.length > 0 && (
        <div className="notice warning" style={{ marginTop: 24 }}>
          <AlertCircle size={16} />
          <span>Cảnh báo hệ thống: {result.warnings.join(", ")}</span>
        </div>
      )}
    </main>
  );
}
