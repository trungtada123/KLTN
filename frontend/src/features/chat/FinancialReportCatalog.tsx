import { useState, type RefObject } from "react";
import { RefreshCw, Search } from "lucide-react";

import type { FinancialReportCatalog, FinancialReportDocument } from "../../api/financialReportsApi";
import { AccessibleDialog } from "../../components/AccessibleDialog";

type ReadyReport = FinancialReportDocument & { document_id: string };

const SCOPE_LABELS = {
  separate: "Riêng",
  consolidated: "Hợp nhất",
  combined: "Tổng hợp",
} as const;

function searchable(text: string) {
  return text.trim().toLocaleLowerCase("vi-VN").normalize("NFD").replace(/\p{M}/gu, "").replaceAll("đ", "d");
}

export function groupReadyReports(documents: FinancialReportDocument[], search: string) {
  const groups = new Map<string, { ticker: string | null; company: string | null; reports: ReadyReport[] }>();
  const terms = searchable(search).split(/\s+/).filter(Boolean);
  for (const report of documents) {
    if (report.status !== "ready" || !report.document_id || report.catalog_current === false) continue;
    const searchText = searchable([report.ticker, report.company_name, report.title].filter(Boolean).join(" "));
    if (!terms.every((term) => searchText.includes(term))) continue;
    const key = report.ticker || report.company_name || report.title;
    const company = report.company_name?.trim() || null;
    const group = groups.get(key) ?? { ticker: report.ticker, company, reports: [] };
    if (!group.company) group.company = company;
    group.reports.push({ ...report, document_id: report.document_id });
    groups.set(key, group);
  }
  return [...groups].sort(([a], [b]) => a.localeCompare(b, "vi")).map(([key, group]) => ({
    key,
    ...group,
    reports: group.reports.sort((a, b) => (b.period_end ?? "").localeCompare(a.period_end ?? "")),
  }));
}

function ReportCatalogList({
  catalog, loading, refreshing, failed, onReload, onSelect, activeId, allowAsk = true,
}: {
  catalog?: FinancialReportCatalog;
  loading: boolean;
  refreshing: boolean;
  failed: boolean;
  onReload: () => void;
  onSelect: (report: ReadyReport) => void;
  activeId?: string;
  allowAsk?: boolean;
}) {
  const [search, setSearch] = useState("");
  const groups = groupReadyReports(catalog?.documents ?? [], search);
  const hasReports = catalog?.enabled === true && catalog.documents.some(
    (report) => report.status === "ready" && report.document_id && report.catalog_current !== false,
  );

  if (loading || (refreshing && !hasReports)) {
    return <p className="chat-report-catalog-state" role="status">Đang tải danh mục báo cáo…</p>;
  }
  if (!catalog || (failed && !hasReports)) return (
    <div className="chat-report-catalog-state" role="alert">
      <p>Chưa tải được danh mục báo cáo tài chính.</p>
      <button type="button" className="secondary-button" onClick={onReload}><RefreshCw size={15} /> Thử lại</button>
    </div>
  );
  if (!catalog.enabled) {
    return <p className="chat-report-catalog-state" role="status">Báo cáo tài chính chưa được bật trên phiên bản này.</p>;
  }
  if (!hasReports) {
    return <p className="chat-report-catalog-state" role="status">Chưa có báo cáo sẵn sàng trong kho.</p>;
  }
  const canAsk = catalog.unified_chat_enabled === true && allowAsk;

  return (
    <>
      {refreshing ? (
        <p className="chat-report-catalog-state" role="status">Đang cập nhật danh mục báo cáo…</p>
      ) : failed && (
        <div className="chat-report-catalog-state" role="alert">
          <p>Chưa cập nhật được danh mục. Đang hiển thị báo cáo từ lần tải trước.</p>
          <button type="button" className="secondary-button" onClick={onReload}><RefreshCw size={15} /> Thử lại</button>
        </div>
      )}
      <label className="chat-report-catalog-search">
        <span>Mã cổ phiếu hoặc tên công ty</span>
        <span className="chat-report-catalog-field">
          <Search size={16} aria-hidden="true" />
          <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Nhập mã hoặc tên công ty" />
        </span>
      </label>
      {!canAsk && <p className="chat-report-catalog-state" role="status">{allowAsk ? "Chưa thể đặt câu hỏi từ danh mục trên phiên bản này." : "Bạn vẫn có thể xem kho báo cáo. Hãy kiểm tra lại phiên để tiếp tục hỏi đáp."}</p>}
      {!groups.length && <p className="chat-report-catalog-state" role="status">Không tìm thấy báo cáo phù hợp với tìm kiếm.</p>}
      {groups.map((group) => (
        <section className="chat-report-catalog-group" key={group.key}>
          <h3>{group.ticker || group.company || "Báo cáo tài chính"} {group.ticker && group.company && <span>{group.company}</span>}</h3>
          <ul>
            {group.reports.map((report) => {
              const period = report.period || report.title;
              const scope = report.catalog_scope ? SCOPE_LABELS[report.catalog_scope] : null;
              const active = report.document_id === activeId;
              return (
                <li key={report.document_id}>
                  <div>
                    <strong>{period}</strong>
                    {scope
                      ? !searchable(period).includes(searchable(scope)) && <span>{scope}</span>
                      : <span>Chưa rõ phạm vi</span>}
                  </div>
                  {canAsk && (
                    <button
                      type="button"
                      className="secondary-button"
                      onClick={() => onSelect(report)}
                      disabled={active}
                      aria-label={active ? undefined : `Hỏi về báo cáo này · ${report.title}`}
                    >
                      {active ? "Đang chọn" : "Hỏi về báo cáo này"}
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </>
  );
}

export function FinancialReportCatalogDialog({
  open, onClose, returnFocusRef, ...listProps
}: Parameters<typeof ReportCatalogList>[0] & {
  open: boolean;
  onClose: () => void;
  returnFocusRef: RefObject<HTMLElement | null>;
}) {
  return (
    <AccessibleDialog open={open} onClose={onClose} returnFocusRef={returnFocusRef} title="Báo cáo đang có" className="chat-report-catalog">
      {open && <ReportCatalogList {...listProps} />}
    </AccessibleDialog>
  );
}
