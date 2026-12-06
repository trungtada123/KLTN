import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { marketTime } from "../../../frontend/src/features/market/marketPresentation";
import { adminApi, type AdminFinancialEtl, type AdminFinancialEtlReport, type AdminFinancialSchedule } from "../api/adminApi";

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
const financialEtlKey = ["admin", "financial-etl"];

export function useAdminFinancialEtl() {
  return useQuery({ queryKey: financialEtlKey, queryFn: adminApi.financialEtl, refetchInterval: 10_000, retry: false });
}

export function AdminFinancialEtlPanel({ csrf }: ControlsProps) {
  const query = useAdminFinancialEtl();
  return <section className="panel" aria-label="ETL báo cáo tài chính">
    <h2>ETL báo cáo tài chính</h2>
    <AdminFinancialEtlControls csrf={csrf} query={query} />
  </section>;
}

function verifiedPeriodLabel(period: AdminFinancialEtlReport["verified_period"]) {
  if (!period) return null;
  if (period.frequency === "quarterly") return `Quý ${period.quarter}/${period.year}`;
  if (period.frequency === "semiannual") return `Bán niên ${period.year}`;
  return `Năm ${period.year}`;
}

export function ReportEvidence({ report }: { report: AdminFinancialEtlReport }) {
  const fromDisclosure = report.identity_source === "cafef_disclosure";
  const sourceLabel = fromDisclosure ? "Theo công bố CafeF" : "Nguồn công bố";
  return <><dl className="admin-identity-evidence">
    {evidenceFields.map(([key, label]) => {
      const evidence = report.identity_evidence?.[key];
      let value = evidence?.value;
      if (value && key === "scope") value = scopeLabels[value];
      if (value && key === "period") {
        const [year, month, day] = value.split("-");
        const label = verifiedPeriodLabel(report.verified_period);
        if (month?.startsWith("Q")) value = label ?? `Quý ${month.slice(1)}/${year}`;
        else if (month === "H1") value = label ?? `Bán niên ${year}`;
        else if (month && day) value = label ? `${label} · Chốt ${day}/${month}/${year}` : `Ngày chốt ${day}/${month}/${year}`;
        else if (!month) value = label ?? `Năm ${year}`;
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
  </dl>
    {report.source_url ? <a href={report.source_url} className="admin-source-pdf" target="_blank" rel="noreferrer">{sourceLabel}</a>
      : fromDisclosure && <small>{sourceLabel}</small>}
  </>;
}

function FinancialReports({ review, ready, readyCount }: {
  review: AdminFinancialEtl["pending_review"];
  ready?: AdminFinancialEtl["ready_reports"];
  readyCount: number | null;
}) {
  const rows = [
    ...review.items.map(report => ({ report, pending: true })),
    ...(ready?.items ?? []).map(report => ({ report, pending: false })),
  ];
  const counts = [
    review.count != null && `${review.count} cần kiểm tra`,
    readyCount != null && `${readyCount} chờ đưa vào kho`,
  ].filter(Boolean);
  const total = review.count != null && readyCount != null ? review.count + readyCount : null;
  return <details className="admin-source-release">
    <summary><strong>Hồ sơ cần xử lý</strong>{counts.length > 0 && <span className="admin-queue-counts">{counts.join(" · ")}</span>}</summary>
    {rows.length > 0 ? <div className="table-wrap" tabIndex={0} role="region" aria-label="Hồ sơ cần xử lý">
      <table><thead><tr><th scope="col">Báo cáo</th><th scope="col">Trạng thái</th><th scope="col">Tài liệu</th></tr></thead>
        <tbody>{rows.map(({ report: item, pending }, index) => {
          const period = pending ? null : verifiedPeriodLabel(item.verified_period);
          const scope = scopeLabels[item.identity_evidence?.scope?.value ?? ""]?.toLowerCase();
          const title = period ? `BCTC${scope ? ` ${scope}` : ""} · ${period}` : item.title;
          return <tr key={`${item.ticker}-${item.sha256 ?? index}`}>
            <td><strong>{item.ticker}</strong>{title && <div>{title}</div>}
            </td>
            <td><strong>{pending ? "Cần kiểm tra" : "Chờ đưa vào kho"}</strong>
              {pending && <small>{reviewReasons[item.reason ?? ""] ?? "Cần đối chiếu với nguồn công bố."}</small>}
            </td>
            <td><div className="admin-review-links">
              {item.pdf_url && <a href={item.pdf_url} className="admin-source-pdf" target="_blank" rel="noreferrer"
                aria-label={`${pending ? "Mở PDF chờ duyệt" : "Mở PDF"} ${title ?? item.ticker}`}>Mở PDF</a>}
            </div>
              <details className="admin-report-evidence">
                <summary>Xem bằng chứng</summary>
                <ReportEvidence report={item} />
                {period && item.title && item.title !== title && <small>Nhãn từ nguồn · {item.title}</small>}
                {item.observed_at && <small>Phát hiện {marketTime(item.observed_at)}</small>}
              </details>
            </td>
          </tr>;
        })}</tbody>
      </table>
    </div> : <p className="muted">{total === 0 ? "Không có hồ sơ cần xử lý." : "Chưa có chi tiết hàng chờ."}</p>}
    {rows.length > 0 && total != null && total > rows.length &&
      <p className="muted">Đang hiển thị {rows.length}/{total} hồ sơ.</p>}
  </details>;
}

export function AdminFinancialEtlControls({ csrf, query }: ControlsProps & { query: UseQueryResult<AdminFinancialEtl> }) {
  const cache = useQueryClient();
  const [draftTime, setDraftTime] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const refresh = () => {
    void cache.invalidateQueries({ queryKey: financialEtlKey });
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

  const receiptTime = data.latest_result_at;
  const laterFailure = latest?.state !== "completed" && !!latest?.at && (
    !receiptTime || Date.parse(latest.at) > Date.parse(receiptTime)
  );
  const runTime = laterFailure ? latest?.at : receiptTime ?? latest?.at;
  const activity = laterFailure || !collection ? stateLabel(latest?.state ?? data.latest_result)
    : data.latest_result === "incomplete" ? "Lượt quét chưa hoàn tất"
      : collection.complete === true ? "Đã quét xong"
      : collection.complete === false ? "Chưa quét đủ nguồn" : "Chưa xác nhận kết quả quét";

  return <section id="admin-financial-update" className="admin-etl-controls" aria-label="Cập nhật báo cáo">
    <h3>Cập nhật báo cáo</h3>
    <div className="admin-etl-actions">
      <button type="button" className="primary-button" disabled={saving || !data.can_scan || !!activeScan}
        onClick={() => { clearMessage(); scan.mutate(); }}>
        {activeScan ? `Lượt quét · ${stateLabel(activeScan.state)}` : "Quét nguồn ngay"}
      </button>
    </div>
    <p className="admin-queue-activity">{activity}{runTime && ` · ${marketTime(runTime)}`}
      {!laterFailure && collection?.new_jobs != null && ` · ${collection.new_jobs} hồ sơ mới`}
    </p>
    <FinancialReports review={review} ready={data.ready_reports}
      readyCount={data.ready_for_processing ?? data.ready_reports?.count ?? null} />
    <div className="admin-etl-settings">
      <h4>Lịch Prefect</h4>
      <dl className="admin-etl-metrics">
        <div><dt>Tiến trình quét</dt><dd>{runnerLabel}</dd></div>
        <div><dt>Lịch tự động</dt><dd>{schedule ? `${schedule.time} mỗi ngày · ${schedule.enabled ? "Đang bật" : "Đã tạm dừng"}` : "Chưa xác nhận lịch"}</dd></div>
        <div><dt>Lượt kế tiếp</dt><dd>{schedule?.enabled ? schedule.next_run_at ? marketTime(schedule.next_run_at) : "Đang chờ Prefect xếp lịch" : "—"}</dd></div>
        <div><dt>Chế độ</dt><dd>{schedule?.scan_only === true ? "Thu và kiểm tra PDF"
          : schedule?.scan_only === false ? "Thu và xử lý BCTC" : "Chưa xác nhận"}</dd></div>
      </dl>
      {schedule?.scan_only === true && <p>PDF mới được đưa vào hàng chờ kiểm tra hoặc xử lý. Lịch này không thay đổi kho BCTC đang phục vụ Chat.</p>}
      {collection?.tickers.length ? <p>Phạm vi lượt gần nhất · {collection.tickers.join(", ")}</p> : null}
      {data.already_in_catalog?.count != null && <p>{data.already_in_catalog.count} hồ sơ quét được đã có trong kho.</p>}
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
