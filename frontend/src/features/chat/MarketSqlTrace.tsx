import { useState } from "react";
import { CodeXml, Copy } from "lucide-react";
import type { QuerySection } from "../../types/api";
import "./MarketSqlTrace.css";

function Statement({ title, sql }: { title: string; sql: string }) {
  const [message, setMessage] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(sql);
      setMessage("Đã sao chép");
    } catch {
      setMessage("Hãy chọn nội dung SQL và sao chép thủ công.");
    }
  }
  return <div className="market-statement">
    <div className="market-statement-head">
      <strong>{title}</strong>
      <button type="button" onClick={copy} aria-label={"Sao chép " + title}>
        <Copy size={14} aria-hidden="true" /> Sao chép
      </button>
    </div>
    <span role="status">{message}</span>
    <pre tabIndex={0} aria-label={title}><code>{sql}</code></pre>
  </div>;
}

export function MarketSqlTrace({ section }: { section: QuerySection }) {
  const trace = section.sql_trace;
  if (section.service !== "market" || trace?.status !== "COMPLETED"
      || typeof trace.executed_sql !== "string" || !trace.executed_sql.trim()) return null;
  const sql = trace.executed_sql;
  const draft = trace.sql_origin === "model" && typeof trace.raw_sql === "string"
    ? trace.raw_sql.trim() : "";
  return <details className="market-sql-trace">
    <summary><CodeXml size={17} aria-hidden="true" /> Xem SQL thị trường</summary>
    {draft && draft !== sql.trim() && <>
      <Statement title="SQL do AI tạo sau rà soát" sql={draft} />
      <p>Máy chủ giới hạn phạm vi dữ liệu và số dòng trước khi gửi truy vấn đến PostgreSQL.</p>
    </>}
    <Statement title="SQL đã thực thi trên PostgreSQL" sql={sql} />
  </details>;
}
