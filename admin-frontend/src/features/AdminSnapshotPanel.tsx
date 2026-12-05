import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { adminApi } from "../api/adminApi";
import { MarketChart } from "../../../frontend/src/components/MarketChart";
import { marketNumber, marketTime } from "../../../frontend/src/features/market/marketPresentation";
import type { FullMarketStatus } from "../../../frontend/src/types/api";

const states: Record<string, string> = {
  running: "Đang chạy", complete: "Hoàn tất", partial: "Hoàn tất một phần", failed: "Thất bại",
};
const reasons: Record<string, string> = {
  non_finite_number: "Giá trị NaN/vô cực", missing_required_field: "Thiếu trường bắt buộc",
  malformed_row: "Dòng sai định dạng", conflicting_duplicate: "Dòng trùng có số liệu mâu thuẫn",
  future_timestamp: "Dữ liệu ở tương lai", out_of_range: "Ngoài khoảng ngày yêu cầu",
  wrong_symbol: "Sai mã chứng khoán", empty_history: "Nguồn chưa có lịch sử",
  invalid_pagination: "Phân trang chưa đầy đủ", invalid_ohlc: "Khoảng giá OHLC không hợp lệ",
  invalid_volume: "Khối lượng không hợp lệ", invalid_numeric: "Giá trị không phải số",
  provider_timeout: "Nguồn hết thời gian phản hồi", source_error: "Lỗi nguồn dữ liệu",
};

const sessionDate = (value?: string | null) => value?.split("-").reverse().join("/") ?? "Chưa xác nhận";

export function AdminSnapshotPanel({ market, servingId, closedSession }: {
  market?: FullMarketStatus; servingId?: string | null; closedSession?: string | null;
}) {
  const [params] = useSearchParams();
  const [choice, setChoice] = useState(params.get("snapshot") || "");
  const [ticker, setTicker] = useState(params.get("ticker") || "");
  const [showHistory, setShowHistory] = useState(params.has("snapshot"));
  const catalog = useQuery({
    queryKey: ["admin", "snapshots"], queryFn: adminApi.snapshots, enabled: showHistory,
  });
  const receipts = useQuery({
    queryKey: ["admin", "etl-runs"], queryFn: adminApi.etlRuns, refetchInterval: 30000,
  });
  const snapshots = catalog.data?.snapshots ?? [];
  const snapshot = snapshots.find(item => item.id === choice)
    ?? snapshots.find(item => item.id === servingId) ?? snapshots[0];
  const id = snapshot?.id ?? "";
  const symbol = ticker && snapshot?.tickers.includes(ticker) ? ticker : snapshot?.tickers[0] ?? "";
  const history = useQuery({
    queryKey: ["admin", "snapshot-history", id, symbol],
    queryFn: () => adminApi.snapshotHistory(id, symbol), enabled: showHistory && Boolean(id && symbol),
  });
  const latest = receipts.data?.runs[0];

  return <section className="panel" aria-label="ETL thị trường">
    <h2>ETL thị trường</h2>
    <dl className="admin-etl-metrics">
      <div><dt>Phiên đã công bố</dt><dd>{sessionDate(closedSession)}</dd></div>
      <div><dt>Mã có lịch sử</dt><dd>{marketNumber(market?.ready_count)} / {marketNumber(market?.expected_count)}</dd></div>
      <div><dt>Nguồn chưa có phiên</dt><dd>{marketNumber(market?.no_data_count)}</dd></div>
      <div><dt>Chờ nạp / chờ thử lại</dt><dd>{marketNumber(market?.pending_count)} / {marketNumber(market?.failed_count)}</dd></div>
      <div><dt>Lượt nạp gần nhất</dt><dd>{latest ? states[latest.status] ?? latest.status : "Chưa ghi nhận"}</dd></div>
      <div><dt>Dòng bị loại trong lượt</dt><dd>{marketNumber(latest?.rejected_count)}</dd></div>
    </dl>
    {receipts.isError && <p role="alert">Không đọc được biên nhận ETL.</p>}
    {!receipts.isPending && !receipts.isError && !latest && <p>Chưa có lượt ETL được ghi nhận.</p>}
    {latest && <div className="table-wrap" tabIndex={0} role="region" aria-label="Các lượt nạp thị trường">
      <table>
        <thead><tr><th scope="col">Bắt đầu</th><th scope="col">Kết quả</th><th scope="col">Mã đã yêu cầu</th>
          <th scope="col">Dòng hợp lệ</th><th scope="col">Dòng bị loại</th><th scope="col">Chi tiết</th></tr></thead>
        <tbody>{receipts.data?.runs.map(run => <tr key={run.id}>
          <td>{marketTime(run.started_at)}</td><td>{states[run.status] ?? run.status}</td>
          <td>{marketNumber(run.requested_tickers.length)}</td><td>{marketNumber(run.accepted_count)}</td>
          <td>{marketNumber(run.rejected_count)}</td><td><details>
            <summary>Xem biên nhận</summary>
            <p>{run.snapshot_id ? `Phiên bản công bố ${run.snapshot_id}` : "Chưa công bố phiên bản"}</p>
            {run.error_code && <p>{reasons[run.error_code] ?? run.error_code}</p>}
            {Object.entries(run.quality).filter(([, value]) => value.status !== "accepted").map(([name, value]) =>
              <p key={name}>{name} · {value.reason ? reasons[value.reason] ?? value.reason : "Thiếu dữ liệu"}</p>
            )}
          </details></td>
        </tr>)}</tbody>
      </table>
    </div>}
    <details className="admin-source-release" open={showHistory}
      onToggle={event => setShowHistory(event.currentTarget.open)}>
      <summary>Phiên bản dữ liệu đã công bố</summary>
      <p>Tra lại lịch sử do ETL tạo theo từng phiên bản.</p>
      {catalog.isError && <p role="alert">Không tải được danh sách phiên bản.</p>}
      {!catalog.isPending && !catalog.isError && !snapshot && <p>Chưa có dữ liệu lịch sử đã công bố.</p>}
      <label>Phiên bản <select value={id} onChange={event => { setChoice(event.target.value); setTicker(""); }}>
        {!id && <option value="">Chọn phiên bản</option>}
        {snapshots.map(item => <option key={item.id} value={item.id}>
          {marketTime(item.as_of)} · {marketNumber(item.tickers.length)} mã{item.id === servingId ? " · Đang phục vụ" : ""}
        </option>)}
      </select></label>
      {snapshot && <>
        <p>{marketNumber(snapshot.row_count)} dòng · {marketNumber(snapshot.no_data_symbols?.length ?? 0)} mã chưa có lịch sử</p>
        <label>Mã cổ phiếu <select value={symbol} onChange={event => setTicker(event.target.value)}>
          {snapshot.tickers.map(name => <option key={name}>{name}</option>)}
        </select></label>
        {history.isLoading && <p>Đang tải lịch sử đã lưu…</p>}
        {history.isError && <p role="alert">Chưa đọc được dữ liệu của mã trong phiên bản này.</p>}
        {history.data && <>
          <p>{marketNumber(history.data.bars.length)} phiên · {history.data.bars[0]?.timestamp.slice(0, 10)} đến {history.data.bars.at(-1)?.timestamp.slice(0, 10)}</p>
          <MarketChart key={`${id}:${symbol}`} bars={history.data.bars} />
        </>}
        <details><summary>Định danh dữ liệu</summary><p>{snapshot.id}</p><p>SHA-256 · {snapshot.content_hash}</p></details>
      </>}
    </details>
  </section>;
}
