import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { marketTime } from "../../../frontend/src/features/market/marketPresentation";
import { adminApi, type AdminFinancialEtlReport, type AdminFinancialSchedule } from "../api/adminApi";

const runLabels: Record<string, string> = {
  scheduled: "Đã xếp lịch", pending: "Đang chờ", running: "Đang chạy",
  completed: "Đã chạy xong", failed: "Có lỗi", crashed: "Bị gián đoạn",
  cancelled: "Đã hủy", cancelling: "Đang hủy", paused: "Tạm dừng",
  queued: "Đã xếp lượt", interrupted: "Bị gián đoạn", ok: "Đã thu xong",
  partial: "Thu được một phần", disabled: "Đã tắt", verified: "Đã qua xác minh",
  work_pending: "Còn hồ sơ chờ xử lý", no_new_reports: "Chưa có báo cáo mới",
  incomplete: "Chưa hoàn tất", coalesced: "Đã gộp lượt",
};
const reviewReasons: Record<string, string> = {
  identity_unconfirmed: "Cần xác minh công ty, kỳ và loại báo cáo.",
  identity_needs_local_ocr: "PDF dạng ảnh quét. Cần đọc chữ trên trang bìa.",
  identity_local_ocr_inconclusive: "Đã thử đọc chữ trên PDF, còn thiếu căn cứ xác minh công ty, kỳ hoặc loại báo cáo.",
  identity_period_conflict: "Kỳ báo cáo đọc từ PDF khác với thông tin nguồn.",
};
const scopeLabels: Record<string, string> = {
  separate: "Riêng", parent: "Công ty mẹ", consolidated: "Hợp nhất", combined: "Tổng hợp",
};
const evidenceFields = [
  ["company", "Doanh nghiệp"], ["period", "Kỳ báo cáo"], ["scope", "Phạm vi"],
] as const;

function stateLabel(status?: string | null) {
  return runLabels[status?.toLowerCase() ?? ""] ?? "Chưa có kết quả";
}

function errorLabel(cause: unknown) {
  return cause instanceof Error ? cause.message : "Chưa thực hiện được thao tác.";
}

type ControlsProps = { csrf: string };
type CatalogReport = AdminFinancialEtlReport & { matched_catalog?: "serving" | "approved" };

function ReportEvidence({ report }: { report: AdminFinancialEtlReport }) {
  return <dl className="admin-identity-evidence">
    {evidenceFields.map(([key, label]) => {
      const evidence = report.identity_evidence?.[key];
      let value = evidence?.value;
      if (value && key === "scope") value = scopeLabels[value];
      if (value && key === "period") {
        const [year, month, day] = value.split("-");
        if (month?.startsWith("Q")) value = `Quý ${month.slice(1)}/${year}`;
        else if (month && day) value = `Ngày chốt ${day}/${month}/${year}`;
      }
      const page = evidence?.page;
      return <div key={key}>
        <dt>{label}</dt>
        <dd>{value ?? <span className="muted">Chưa xác nhận</span>}
          {value && page != null && <small>
            {report.pdf_url ? <a href={`${report.pdf_url}#page=${page}`} target="_blank" rel="noreferrer"
              aria-label={`Mở trang PDF ${page} để xem bằng chứng ${label.toLowerCase()}`}>Trang PDF {page}</a>
              : `Trang PDF ${page}`}
          </small>}
        </dd>
      </div>;
    })}
  </dl>;
}

function FinancialReports({ reports, title, pending = false }: {
  reports?: { count: number | null; items: CatalogReport[] }; title: string; pending?: boolean;
}) {
  if (!reports?.items.length) return null;
  return <details className="admin-source-release">
    <summary>{title}</summary>
    <div className="table-wrap" tabIndex={0} role="region" aria-label={title}>
      <table><thead><tr><th scope="col">Hồ sơ</th><th scope="col">Bằng chứng</th><th scope="col">Tài liệu</th></tr></thead>
        <tbody>{reports.items.map((item, index) => <tr key={`${item.ticker}-${item.sha256 ?? index}`}>
          <td><strong>{item.ticker}</strong>{item.title && <div>{item.title}</div>}
            {item.observed_at && <small>Phát hiện {marketTime(item.observed_at)}</small>}
            {pending && <small>{reviewReasons[item.reason ?? ""] ?? "Cần đối chiếu nội dung với nguồn công bố."}</small>}
            {item.matched_catalog && <small className="admin-identity-catalog">
              {item.matched_catalog === "serving" ? "Kho chat đang phục vụ" : "Kho đã duyệt"}
            </small>}
          </td>
          <td><ReportEvidence report={item} /></td>
          <td><div className="admin-review-links">
            {item.pdf_url && <a href={item.pdf_url} className="admin-source-pdf" target="_blank" rel="noreferrer"
              aria-label={`${pending ? "Mở PDF chờ duyệt" : "Mở PDF"} ${item.title ?? item.ticker}`}>Mở PDF</a>}
            {item.source_url && <a href={item.source_url} className="admin-source-pdf" target="_blank" rel="noreferrer">Nguồn công bố</a>}
            {!item.source_url && <small className="muted">Chưa có trang công bố</small>}
          </div></td>
        </tr>)}</tbody>
      </table>
    </div>
    {reports.count !== null && reports.count > reports.items.length &&
      <p className="muted">Đang hiển thị {reports.items.length}/{reports.count} hồ sơ.</p>}
  </details>;
}

export function AdminFinancialEtlControls({ csrf }: ControlsProps) {
  const cache = useQueryClient();
  const key = ["admin", "financial-etl"];
  const query = useQuery({ queryKey: key, queryFn: adminApi.financialEtl, refetchInterval: 10_000, retry: false });
  const [draftTime, setDraftTime] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const refresh = () => {
    void cache.invalidateQueries({ queryKey: key });
    void cache.invalidateQueries({ queryKey: ["admin", "audit"] });
  };
  const scan = useMutation({
    mutationFn: () => adminApi.scanFinancial(csrf),
    onSuccess: result => setMessage(result.queued ? "Đã xếp lượt quét nguồn." : "Đã có một lượt quét đang chờ hoặc đang chạy."),
    onSettled: refresh,
  });
  const update = useMutation({
    mutationFn: (schedule: Pick<AdminFinancialSchedule, "time" | "enabled">) => adminApi.updateFinancialSchedule(schedule, csrf),
    onSuccess: schedule => {
      setDraftTime(null);
      setMessage(schedule.enabled ? `Lịch đã lưu lúc ${schedule.time} giờ Việt Nam.` : "Đã tạm dừng lịch ETL tự động.");
    },
    onSettled: refresh,
  });

  if (query.isError) return <p className="notice error" role="alert">
    Chưa đọc được trạng thái ETL BCTC. <button className="secondary-button" onClick={() => void query.refetch()}>Thử lại</button>
  </p>;
  if (!query.data) return <p role="status">Đang đọc trạng thái ETL BCTC…</p>;

  const data = query.data;
  const { schedule, pending_review: review, active_scan: activeScan, latest_run: latest } = data;
  const collection = data.last_collection;
  const saving = update.isPending || scan.isPending;
  const time = draftTime ?? schedule?.time ?? "";
  const runnerLabel = !data.configured ? "Chưa kết nối Prefect"
    : data.runner === "ready" ? "Đang nhận lượt từ Prefect"
      : data.runner === "offline" ? "Worker chưa sẵn sàng" : "Chưa xác nhận worker";
  const canSchedule = !!schedule && data.can_edit_schedule;

  function clearMessage() {
    setMessage("");
    scan.reset();
    update.reset();
  }

  return <section className="admin-etl-controls" aria-label="Vận hành ETL báo cáo tài chính">
    <h3>Vận hành ETL báo cáo tài chính</h3>
    <dl className="admin-etl-metrics">
      <div><dt>Worker Prefect</dt><dd>{runnerLabel}</dd></div>
      <div><dt>Lịch tự động</dt><dd>{schedule ? `${schedule.time} mỗi ngày · ${schedule.enabled ? "Đang bật" : "Đã tạm dừng"}` : "Chưa xác nhận lịch"}</dd></div>
      <div><dt>Lượt theo lịch kế tiếp</dt><dd>{schedule?.enabled ? marketTime(schedule.next_run_at) : "—"}</dd></div>
      <div><dt>Kết quả gần nhất</dt><dd>{latest ? `${stateLabel(latest.state)} · ${marketTime(latest.at)}` : "Chưa có kết quả"}</dd></div>
      <div><dt>Hồ sơ chờ duyệt</dt><dd>{review.count ?? "Chưa xác nhận"}</dd></div>
      {data.ready_for_processing != null && <div><dt>Đã xác minh PDF, chờ xử lý</dt><dd>{data.ready_for_processing}</dd></div>}
      {data.already_in_catalog?.count != null && <div><dt>Đã có trong kho</dt><dd>{data.already_in_catalog.count}</dd></div>}
    </dl>
    {data.latest_result && <p>Biên bản gần nhất · {stateLabel(data.latest_result)}
      {data.latest_result_at && ` · ${marketTime(data.latest_result_at)}`}
    </p>}
    {collection && <div className="admin-etl-collection">
      {collection.tickers.length > 0 && <p>
        Phạm vi lượt gần nhất ({collection.tickers.length} mã) · {collection.tickers.join(", ")}
      </p>}
      <p>{collection.complete === true ? "Đã quét xong nguồn"
        : collection.complete === false ? "Chưa quét đủ nguồn" : "Chưa xác nhận kết quả quét"}
        {collection.new_jobs !== null && ` · ${collection.new_jobs} hồ sơ mới`}
        {collection.scan_only && " · Chỉ quét nguồn"}
      </p>
    </div>}
    <FinancialReports reports={review} title="Hồ sơ đang chờ duyệt" pending />
    <FinancialReports reports={data.ready_reports} title="Hồ sơ đã xác minh PDF" />
    <FinancialReports reports={data.already_in_catalog} title="Hồ sơ đã khớp với kho" />
    <div className="admin-etl-actions">
      <button type="button" className="primary-button" disabled={saving || !data.can_scan || !!activeScan}
        onClick={() => { clearMessage(); scan.mutate(); }}>
        {activeScan ? `Lượt quét · ${stateLabel(activeScan.state)}` : "Quét nguồn ngay"}
      </button>
      {schedule && <form className="admin-etl-actions" onSubmit={event => {
        event.preventDefault();
        clearMessage();
        update.mutate({ time, enabled: schedule.enabled });
      }}>
        <label>Giờ chạy Việt Nam
          <input type="time" aria-label="Giờ chạy Việt Nam" value={time}
            onChange={event => setDraftTime(event.target.value)} required disabled={saving || !canSchedule} />
        </label>
        <button type="submit" className="secondary-button"
          disabled={saving || !canSchedule || !time || time === schedule.time}>Lưu giờ</button>
        <button type="button" className="secondary-button" disabled={saving || !canSchedule}
          onClick={() => { clearMessage(); update.mutate({ time: schedule.time, enabled: !schedule.enabled }); }}>
          {schedule.enabled ? "Tạm dừng lịch" : "Bật lại lịch"}
        </button>
      </form>}
    </div>
    <p className="muted">Quét nguồn và xác minh thông tin PDF. Lập chỉ mục và xuất bản kho được xử lý riêng.</p>
    {message && <p role="status">{message}</p>}
    {(scan.error || update.error) && <p role="alert" className="notice error">{errorLabel(scan.error ?? update.error)}</p>}
  </section>;
}

export function AdminRssControls({ csrf }: ControlsProps) {
  const cache = useQueryClient();
  const key = ["admin", "rss-worker"];
  const query = useQuery({ queryKey: key, queryFn: adminApi.rssWorker, refetchInterval: 5_000, retry: false });
  const [message, setMessage] = useState("");
  const refresh = useMutation({
    mutationFn: () => adminApi.refreshRss(csrf),
    onSuccess: result => setMessage(result.status === "running" ? "Worker đang thu RSS."
      : result.duplicate ? "Đã có yêu cầu thu RSS đang chờ." : "Đã xếp lượt thu RSS."),
    onSettled: () => {
      void cache.invalidateQueries({ queryKey: key });
      void cache.invalidateQueries({ queryKey: ["admin", "audit"] });
    },
  });
  const completed = query.data?.request?.completed_at;
  useEffect(() => {
    if (completed) void cache.invalidateQueries({ queryKey: ["admin", "news"] });
  }, [cache, completed]);

  if (query.isError) return <p className="notice error" role="alert">
    Chưa đọc được trạng thái worker RSS. <button className="secondary-button" onClick={() => void query.refetch()}>Thử lại</button>
  </p>;
  if (!query.data) return <p role="status">Đang đọc trạng thái worker RSS…</p>;
  const { status, heartbeat_at: heartbeat, interval_seconds: interval, next_due_at: next, request } = query.data;
  const label = status === "running" ? "Đang thu RSS" : status === "idle" ? "Đang chờ lượt" : "Chưa xác nhận worker RSS đang chạy";
  const pending = request?.status === "queued" || request?.status === "running";
  const submitted = refresh.data;
  const showSubmission = submitted?.request_id
    ? request?.id !== submitted.request_id
    : status === "running";

  return <section className="admin-etl-controls" aria-label="Vận hành RSS">
    <h3>Vận hành RSS</h3>
    <dl className="admin-etl-metrics">
      <div><dt>Worker</dt><dd>{label}</dd></div>
      <div><dt>Tín hiệu gần nhất</dt><dd>{marketTime(heartbeat)}</dd></div>
      <div><dt>Chu kỳ</dt><dd>{interval === null ? "—" : `${interval / 60} phút`}</dd></div>
      <div><dt>Dự kiến thu tiếp</dt><dd>{status === "unavailable" ? "—" : marketTime(next)}</dd></div>
      {request && <div><dt>Lượt yêu cầu từ Admin</dt><dd>{stateLabel(request.outcome ?? request.status)}</dd></div>}
    </dl>
    <div className="admin-etl-actions">
      <button type="button" className="primary-button" disabled={status !== "idle" || pending || refresh.isPending}
        onClick={() => { setMessage(""); refresh.mutate(); }}>Thu RSS ngay</button>
    </div>
    {message && showSubmission && <p role="status">{message}</p>}
    {refresh.error && <p role="alert" className="notice error">{errorLabel(refresh.error)}</p>}
  </section>;
}
