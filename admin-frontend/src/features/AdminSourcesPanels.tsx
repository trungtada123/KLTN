import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ExternalLink, RefreshCw } from "lucide-react";
import { marketNumber, marketTime } from "../../../frontend/src/features/market/marketPresentation";
import { adminApi, type AdminFinancialCatalog, type AdminFinancialScope, type AdminNewsObservation } from "../api/adminApi";
import { AdminRssControls, ReportEvidence, useAdminFinancialEtl } from "./AdminEtlControls";

const scopes: Record<AdminFinancialScope, string> = {
  "": "Tất cả", separate: "Riêng", consolidated: "Hợp nhất", combined: "Tổng hợp", unknown: "Chưa xác nhận",
};
const phases: Record<string, string> = {
  routing: "Hiểu câu hỏi", planning: "Hiểu câu hỏi", generation: "Sinh SQL", generating_sql: "Sinh SQL",
  review: "Rà SQL", reviewing_sql: "Rà SQL", repair: "Sửa SQL", repairing_sql: "Sửa SQL",
  synthesis: "Tổng hợp", interpretation: "Hiểu câu hỏi",
  sql_generation: "Sinh SQL", sql_review: "Rà SQL", sql_repair: "Sửa SQL",
};
const labels: Record<string, string> = {
  unknown: "Chưa xác nhận", unconfirmed: "Chưa xác nhận", installed: "Kho đã cài",
  serving: "Đang phục vụ", confirmed: "Chỉ mục đã đối chiếu", ready: "Sẵn sàng",
  published: "Có kho lịch sử", ok: "Đã hoàn tất", success: "Thành công", partial: "Kết quả một phần",
  failed: "Có lỗi", error: "Có lỗi", disabled: "Đã tắt", unavailable: "Tạm gián đoạn",
  configured: "Đã cấu hình", not_configured: "Chưa cấu hình", cold: "Chưa khởi động bộ đọc",
  warming: "Đang khởi động", receiving: "Đang nhận dữ liệu", connected: "Đã kết nối",
  connected_waiting: "Đã kết nối, đang chờ dữ liệu", outside_session: "Ngoài phiên",
  stale: "Lần ghi nhận đã cũ", pending: "Đang chờ", timeout: "Hết thời gian", rate_limited: "Giới hạn lượt gọi",
  observed: "Đã có kết quả ghi nhận", idle: "Đã kết nối, chưa thấy giao dịch mới", connecting: "Đang kết nối",
  interrupted: "Luồng bị gián đoạn", stopped: "Đã dừng", rejected: "Chưa qua kiểm tra",
  verified: "Đã xác minh", incomplete: "Chưa hoàn tất", work_pending: "Còn việc cần xử lý",
  no_new_reports: "Chưa có báo cáo mới", coalesced: "Dùng kết quả lượt đang chạy",
  no_results: "Chưa có kết quả", no_articles: "Chưa có bài", degraded: "Một phần nguồn bị lỗi",
  offline: "Chưa thấy worker hoạt động", polling: "Đang nhận tin nhắn",
  reconnecting: "Đang kết nối lại", unauthorized: "Xác thực thất bại",
  conflict: "Trùng phiên nhận tin", webhook_conflict: "Trùng cấu hình webhook",
  running: "Đang chạy", completed: "Hoàn tất", cancelled: "Đã hủy", crashed: "Bị gián đoạn",
  scheduled: "Đã lên lịch", rss_idle: "Đang chờ lượt thu",
};
const warningLabels: Record<string, string> = {
  provider_failed: "Nguồn phản hồi lỗi", provider_timeout: "Nguồn hết thời gian",
  provider_incomplete: "Nguồn phản hồi một phần", invalid_configuration: "Cấu hình nguồn chưa hợp lệ",
  cycle_failed: "Lượt thu thất bại", malformed_feed: "RSS không hợp lệ", storage_failed: "Lỗi lưu dữ liệu",
  http_error: "Nguồn phản hồi lỗi HTTP", timeout: "Nguồn hết thời gian",
  network_error: "Lỗi kết nối nguồn", invalid_feed: "RSS không hợp lệ",
};
const serviceErrors: Record<string, string> = {
  provider_unavailable: "Dịch vụ phản hồi lỗi", rate_limited: "Giới hạn lượt gọi", timeout: "Hết thời gian",
  invalid_output: "Kết quả chưa qua kiểm tra", configuration: "Lỗi cấu hình", request_rejected: "Yêu cầu bị từ chối",
};
const financialRunSources = {
  deployment: "Lượt theo deployment", direct: "Lượt chạy trực tiếp", receipt: "Biên nhận ETL",
};

function Status({ value }: { value: string | null | undefined }) {
  const tone = ["failed", "error", "unavailable", "timeout", "rate_limited", "offline", "unauthorized", "conflict", "webhook_conflict", "crashed"].includes(value ?? "") ? "alert"
    : ["published", "ready", "receiving", "ok", "success", "confirmed", "serving", "polling", "completed"].includes(value ?? "")
      ? "good" : "neutral";
  return <span className={"admin-source-status " + tone}>{labels[value ?? ""] ?? "Chưa xác nhận"}</span>;
}

function Observed({ time }: { time: string | null | undefined }) {
  return <span className="admin-source-observation">{time ? `Ghi nhận lúc ${marketTime(time)}` : "Chưa có thời điểm ghi nhận"}</span>;
}

function WorkerStatus({ worker }: { worker: AdminFinancialCatalog["worker"] }) {
  return <>
    <Status value={worker.status} />
    <Observed time={worker.observed_at} />
    {worker.status !== worker.startup_status && worker.startup_status &&
      <small>Lần khởi động gần nhất · {labels[worker.startup_status]}</small>}
  </>;
}

function Pagination({ total, offset, pending, setOffset }: {
  total: number; offset: number; pending: boolean; setOffset: (offset: number) => void;
}) {
  if (total <= 25) return null;
  return <div className="market-pagination">
    <button disabled={offset === 0 || pending} onClick={() => setOffset(Math.max(0, offset - 25))}>Trước</button>
    <span>{offset + 1}–{Math.min(total, offset + 25)} / {marketNumber(total)}</span>
    <button disabled={offset + 25 >= total || pending} onClick={() => setOffset(offset + 25)}>Sau</button>
  </div>;
}

function PanelHeader({ title, description, busy, refresh }: {
  title: string; description: string; busy: boolean; refresh: () => void;
}) {
  return <div className="panel-heading admin-source-heading">
    <div><h2>{title}</h2><p>{description}</p></div>
    <button type="button" className="secondary-button" onClick={refresh} disabled={busy}>
      <RefreshCw size={16} aria-hidden="true" /> Làm mới
    </button>
  </div>;
}

function ReadError({ label }: { label: string }) {
  return <p className="notice error" role="alert">Chưa đọc được {label}. Hãy kiểm tra phiên quản trị rồi làm mới.</p>;
}

function NewsCheck({ value, configured }: { value: AdminNewsObservation | undefined; configured?: boolean }) {
  if (configured === false) return <small>Không dùng RSS</small>;
  const stale = value?.status === "unknown" && value.observed_at != null;
  return <>
    <Status value={stale ? "stale" : value?.status} />
    <Observed time={value?.observed_at} />
    {stale && value.last_status && <small>Lần trước {labels[value.last_status]?.toLocaleLowerCase("vi-VN")}</small>}
    {value?.checked_count != null && value.success_count != null &&
      <small>{value.success_count}/{value.checked_count} lượt có phản hồi dùng được</small>}
    {value?.last_success_at && <small>Thành công gần nhất {marketTime(value.last_success_at)}</small>}
    {value?.error_code && warningLabels[value.error_code] && <small>{warningLabels[value.error_code]}</small>}
  </>;
}

export function AdminFinancialPanel({ openEtl }: { openEtl: () => void }) {
  const [draft, setDraft] = useState({ ticker: "", period: "", scope: "" as AdminFinancialScope });
  const [filters, setFilters] = useState(draft);
  const [offset, setOffset] = useState(0);
  const query = useQuery({ queryKey: ["admin", "financial", filters, offset],
    queryFn: () => adminApi.financialCatalog(filters, offset), placeholderData: keepPreviousData, retry: false });
  const etl = useAdminFinancialEtl();
  const matched = etl.data?.already_in_catalog?.items ?? [];
  const data = query.data;
  return <section className="panel admin-source-panel" aria-label="Kho báo cáo tài chính">
    <PanelHeader title="Kho báo cáo tài chính" description="Tra cứu báo cáo và mở PDF mà Astro Fi dùng để trả lời."
      busy={query.isFetching || etl.isFetching} refresh={() => { void query.refetch(); void etl.refetch(); }} />
    {query.isError && <ReadError label="kho báo cáo" />}
    {query.isPending && <p role="status">Đang đọc danh mục BCTC…</p>}
    {data && <>
      <div className="admin-catalog-heading">
        {data.release && <strong>{marketNumber(data.release.document_count)} báo cáo trong kho</strong>}
        <Status value={data.catalog_status} />
        <button type="button" className="secondary-button" onClick={openEtl}>Xem ETL báo cáo tài chính</button>
      </div>
      <form className="admin-source-filters" onSubmit={event => { event.preventDefault(); setOffset(0); setFilters(draft); }}>
        <label>Mã doanh nghiệp<input value={draft.ticker} maxLength={16} placeholder="Ví dụ HPG"
          onChange={event => setDraft({ ...draft, ticker: event.target.value.toUpperCase() })} /></label>
        <label>Kỳ báo cáo<input value={draft.period} maxLength={80} placeholder="Ví dụ 2025"
          onChange={event => setDraft({ ...draft, period: event.target.value })} /></label>
        <label>Phạm vi<select value={draft.scope}
          onChange={event => setDraft({ ...draft, scope: event.target.value as AdminFinancialScope })}>
          {Object.entries(scopes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select></label>
        <button className="primary-button" type="submit">Lọc báo cáo</button>
      </form>
      {data.items.length ? <div className="table-wrap" tabIndex={0} role="region" aria-label="Danh mục BCTC">
        <table><thead><tr><th scope="col">Báo cáo</th><th scope="col">Kỳ và phạm vi</th>
          <th scope="col">Chỉ mục</th><th scope="col">Nguồn PDF</th></tr></thead>
          <tbody>{data.items.map(item => {
            const evidence = matched.find(report => report.ticker === item.ticker && report.sha256 === item.sha256);
            return <tr key={item.document_id}>
              <td><strong>{item.title}</strong></td>
              <td>{item.period_end?.split("-").reverse().join("/") ?? item.period ?? "Chưa xác nhận"}<small>
                {scopes[(item.scope ?? "unknown") as AdminFinancialScope] ?? scopes.unknown}
                {item.current ? " · Bản hiện hành" : " · Bản trong danh mục"}
              </small></td>
              <td><Status value={item.index_state} /></td>
              <td>{item.pdf_url ? <a className="admin-source-pdf" href={item.pdf_url} target="_blank" rel="noreferrer"
                aria-label={"Mở PDF " + item.title}>Mở PDF <ExternalLink size={14} aria-hidden="true" /></a>
                : "Chưa xác nhận"}
                {evidence?.identity_evidence && Object.keys(evidence.identity_evidence).length > 0 &&
                  <details className="admin-report-evidence">
                    <summary>Xem bằng chứng</summary>
                    <ReportEvidence report={{ ...evidence, pdf_url: item.pdf_url }} />
                  </details>}
              </td>
            </tr>;
          })}</tbody>
        </table>
      </div> : <p>{data.catalog_status === "unconfirmed" ? "Chưa xác nhận được danh mục báo cáo." : "Không có báo cáo khớp bộ lọc."}</p>}
      <Pagination total={data.total} offset={offset} pending={query.isFetching} setOffset={setOffset} />
      <details className="admin-source-release"><summary>Tình trạng kho</summary>
        <div className="admin-source-summary">
          <div><h3>Chỉ mục ô số</h3><Status value={data.release?.index_state} /></div>
          <div><h3>{data.worker.source === "reference_main_api" ? "Bộ đọc BCTC bản công khai" : "Bộ đọc BCTC"}</h3>
            <WorkerStatus worker={data.worker} /></div>
          <div><h3>Cập nhật kho gần nhất</h3>
            {data.update ? <><Status value={data.update.status} /><Observed time={data.update.observed_at} />
              <small>{marketNumber(data.update.verified_count)} mục đã kiểm · {marketNumber(data.update.error_count)} lỗi</small>
            </> : <small>Chưa có biên bản cập nhật kho.</small>}
          </div>
        </div>
        {data.release && <dl className="admin-detail-list">
          <div><dt>SHA-256 danh mục nguồn</dt><dd>{data.release.manifest_sha256}</dd></div>
          <div><dt>SHA-256 chỉ mục</dt><dd>{data.release.exact_index_sha256 ?? "Chưa xác nhận"}</dd></div>
        </dl>}
      </details>
    </>}
  </section>;
}

export function AdminNewsEtlPanel({ csrf }: { csrf: string }) {
  const query = useQuery({ queryKey: ["admin", "news", 0], queryFn: () => adminApi.newsSources(0),
    refetchInterval: 15_000, retry: false });
  const data = query.data;
  return <section className="panel admin-source-panel" aria-label="ETL tin tức">
    <PanelHeader title="ETL tin tức" description="Theo dõi lượt thu RSS, trích nội dung và lưu phiên bản bài báo."
      busy={query.isFetching} refresh={() => void query.refetch()} />
    <AdminRssControls csrf={csrf} />
    {query.isError && <ReadError label="biên nhận thu RSS" />}
    {data && <div className="admin-source-summary">
      <div><h3>Lượt thu gần nhất</h3><Status value={data.rss.status} /><Observed time={data.rss.completed_at} /></div>
      <div><h3>Kết quả lưu kho</h3>
        <p>{marketNumber(data.rss.new_urls)} URL mới · {marketNumber(data.rss.new_versions)} phiên bản đã lưu · {marketNumber(data.rss.rejected_articles)} bài bị loại</p>
        {data.rss.warning_codes.length > 0 && <ul>{data.rss.warning_codes.map(code =>
          <li key={code}>{warningLabels[code] ?? code}</li>)}</ul>}
      </div>
      <div><h3>Nguồn thu định kỳ</h3>
        <ul>{data.sources.filter(source => source.rss_scheduled).map(source =>
          <li key={source.source_id}>{source.name} · {marketNumber(source.article_count)} bài trong kho</li>)}</ul>
      </div>
    </div>}
  </section>;
}

export function AdminNewsPanel({ openEtl }: { openEtl: () => void }) {
  const [offset, setOffset] = useState(0);
  const query = useQuery({ queryKey: ["admin", "news", offset], queryFn: () => adminApi.newsSources(offset),
    placeholderData: keepPreviousData, retry: false });
  const data = query.data;
  return <section className="panel admin-source-panel" aria-label="Nguồn Tin tức">
    <PanelHeader title="Nguồn Tin tức" description="Xem bài đã lưu theo nguồn và trạng thái tìm kiếm khi người dùng hỏi."
      busy={query.isFetching} refresh={() => void query.refetch()} />
    <button type="button" className="secondary-button" onClick={openEtl}>Xem ETL tin tức</button>
    {query.isPending && <p role="status">Đang đọc thống kê nguồn…</p>}
    {query.isError && <ReadError label="thống kê Tin tức" />}
    {data && <>
      <div className="admin-source-summary news">
        <div><h3>Tìm web theo câu hỏi</h3><Status value={data.web_search.status === "unknown" && data.web_search.observed_at ? "stale" : data.web_search.status} />
          <Observed time={data.web_search.observed_at} />
          {data.web_search_providers?.length ? <ul>
            {data.web_search_providers.map(provider => <li key={provider.provider}>
              <strong>{provider.provider === "searxng" ? "SearxNG" : "Chỉ mục tin công khai"}</strong>
              <NewsCheck value={provider} />
            </li>)}
          </ul> : null}</div>
      </div>
      <p className="muted">Ngày đăng, lần lưu bài và lần thử lấy RSS được ghi riêng.</p>
      <Observed time={data.observed_at} />
      {data.sources.length ? <div className="table-wrap" tabIndex={0} role="region" aria-label="Bài đã lưu theo nguồn">
        <table><thead><tr><th scope="col">Nguồn</th><th scope="col">Bài đã lưu</th>
          <th scope="col">Lần nhập mới nhất</th><th scope="col">Ngày đăng mới nhất</th>
          <th scope="col">RSS định kỳ</th><th scope="col">RSS khi hỏi</th></tr></thead>
          <tbody>{data.sources.map(source => <tr key={source.source_id}>
            <td><strong>{source.name}</strong></td><td>{marketNumber(source.article_count)}</td>
            <td>{marketTime(source.latest_ingested_at)}</td><td>{marketTime(source.latest_published_at)}</td>
            <td>{source.rss_scheduled ? <NewsCheck value={source.rss_worker} /> : <small>Không thu định kỳ</small>}</td>
            <td><NewsCheck value={source.live_rss} configured={source.rss_configured} /></td>
          </tr>)}</tbody>
        </table>
      </div> : <p>Kho chưa có nguồn tin để thống kê.</p>}
      <Pagination total={data.total} offset={offset} pending={query.isFetching} setOffset={setOffset} />
    </>}
  </section>;
}

export function AdminServicesPanel() {
  const query = useQuery({ queryKey: ["admin", "services"], queryFn: adminApi.services, retry: false });
  const data = query.data;
  return <section className="panel admin-source-panel" aria-label="Tình trạng dịch vụ">
    <PanelHeader title="Tình trạng dịch vụ" description="Xem cấu hình và kết quả ghi nhận từ các dịch vụ đang vận hành."
      busy={query.isFetching} refresh={() => void query.refetch()} />
    {query.isPending && <p role="status">Đang đọc trạng thái…</p>}
    {query.isError && <ReadError label="tình trạng dịch vụ" />}
    {data && <>
      <p className="muted">Admin đọc lúc {marketTime(data.checked_at)}. Thời điểm ghi nhận tùy từng dịch vụ.</p>
      <div className="admin-source-summary services">
        <div><h3>Lịch sử SSI</h3><Status value={data.ssi.history.status} /><Observed time={data.ssi.history.observed_at} />
          {data.ssi.history.as_of && <small>Mốc dữ liệu {marketTime(data.ssi.history.as_of)}</small>}
          {data.ssi.history.snapshot_id && <small>{data.ssi.history.snapshot_id}</small>}</div>
        <div><h3>SSI realtime</h3><Status value={data.ssi.realtime.status} /><Observed time={data.ssi.realtime.observed_at} />
          <small>Giao dịch gần nhất {marketTime(data.ssi.realtime.last_trade_at)}</small></div>
        <div><h3>Bộ đọc BCTC</h3><WorkerStatus worker={data.financial} /></div>
        <div><h3>Prefect ETL báo cáo tài chính</h3>
          <Status value={data.prefect.configured ? data.prefect.runner : "not_configured"} />
          <Observed time={data.prefect.last_polled_at} />
          {data.prefect.schedule && <small>Lịch {data.prefect.schedule.time} giờ Việt Nam · {data.prefect.schedule.enabled ? "Đang bật" : "Đang tắt"}</small>}
          {data.prefect.schedule?.enabled && <small>Lượt kế tiếp {data.prefect.schedule.next_run_at
            ? marketTime(data.prefect.schedule.next_run_at) : "đang chờ Prefect xếp lịch"}</small>}
          {data.prefect.latest_run && <>
            <small>{financialRunSources[data.prefect.latest_run.source ?? "receipt"]} gần nhất · {marketTime(data.prefect.latest_run.at)}</small>
            <Status value={data.prefect.latest_run.state.toLowerCase()} />
          </>}
        </div>
        <div><h3>Telegram</h3><Status value={data.telegram.status} /><Observed time={data.telegram.observed_at} />
          {data.telegram.active_updates != null && <small>{marketNumber(data.telegram.active_updates)} lượt đang xử lý</small>}
          {data.telegram.failed_updates != null && <small>{marketNumber(data.telegram.failed_updates)} lượt thất bại trong lịch sử lưu giữ</small>}
        </div>
        <div><h3>Worker thu RSS</h3><Status value={data.rss.status === "idle" ? "rss_idle" : data.rss.status} />
          <Observed time={data.rss.heartbeat_at} />
          {data.rss.interval_seconds != null && <small>Chu kỳ {marketNumber(data.rss.interval_seconds / 60)} phút</small>}
          {data.rss.next_due_at && <small>Lượt kế tiếp dự kiến {marketTime(data.rss.next_due_at)}</small>}
        </div>
        <div><h3>Gemini</h3><Status value={data.gemini.status} /><Observed time={data.gemini.observed_at} />
          <small>Model chính {data.gemini.model ?? "Chưa xác nhận"}</small>
          {data.gemini.config_observed_at && <small>Cấu hình ghi nhận {marketTime(data.gemini.config_observed_at)}</small>}
          {data.gemini.fallback_model && <small>Model dự phòng {data.gemini.fallback_model}</small>}</div>
      </div>
      <h3 className="admin-service-steps">Ghi nhận gần nhất theo bước AI</h3>
      <p className="muted">Mỗi bước có thể được ghi nhận từ một lượt hỏi khác nhau.</p>
      {data.gemini.stages.length ? <div className="table-wrap" tabIndex={0} role="region" aria-label="Các bước AI">
        <table><thead><tr><th scope="col">Bước</th><th scope="col">Kết quả</th><th scope="col">Model</th>
          <th scope="col">Thời điểm</th></tr></thead>
          <tbody>{data.gemini.stages.map(stage => <tr key={stage.stage}>
            <td>{phases[stage.stage] ?? stage.stage}</td><td><Status value={stage.status} />
              {stage.status === "unknown" && stage.last_status &&
                <small>Lần ghi nhận đã cũ · {labels[stage.last_status]}</small>}
              {stage.http_status != null && <small>HTTP {stage.http_status}</small>}
              {stage.error_code && serviceErrors[stage.error_code] && <small>{serviceErrors[stage.error_code]}</small>}</td>
            <td>{stage.model ?? "Chưa xác nhận"}</td><td>{marketTime(stage.observed_at)}</td>
          </tr>)}</tbody>
        </table>
      </div> : <p>Chưa xác nhận kết quả các bước AI. Thông tin model chỉ phản ánh cấu hình.</p>}
    </>}
  </section>;
}
