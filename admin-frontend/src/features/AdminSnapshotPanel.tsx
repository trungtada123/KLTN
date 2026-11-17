import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { adminApi } from "../api/adminApi";
import { MarketChart } from "../../../frontend/src/components/MarketChart";
import { preferredMarketSnapshot } from "../../../frontend/src/features/market/snapshotSelection";

const states: Record<string,string> = {running:"Đang chạy", complete:"Đầy đủ", partial:"Thiếu dữ liệu", failed:"Thất bại"};
const reasons: Record<string,string> = {
  non_finite_number:"Giá trị NaN/vô cực", missing_required_field:"Thiếu trường bắt buộc",
  malformed_row:"Dòng sai định dạng", conflicting_duplicate:"Dòng trùng nhưng số liệu mâu thuẫn",
  future_timestamp:"Dữ liệu ở tương lai", out_of_range:"Ngoài khoảng ngày yêu cầu",
  wrong_symbol:"Sai mã chứng khoán", empty_history:"Không có lịch sử", invalid_pagination:"Phân trang không đầy đủ",
  invalid_ohlc:"Khoảng giá OHLC không hợp lệ", invalid_volume:"Khối lượng không hợp lệ",
  invalid_numeric:"Giá trị không phải số", provider_timeout:"Nguồn hết thời gian phản hồi", source_error:"Lỗi nguồn dữ liệu",
};

export function AdminSnapshotPanel() {
  const [params] = useSearchParams();
  const [choice,setChoice] = useState(params.get("snapshot") || "");
  const [ticker,setTicker] = useState(params.get("ticker") || "");
  const catalog = useQuery({queryKey:["admin","snapshots"], queryFn:adminApi.snapshots, refetchInterval:30000});
  const receipts = useQuery({queryKey:["admin","etl-runs"], queryFn:adminApi.etlRuns, refetchInterval:30000});
  const id = choice || preferredMarketSnapshot(catalog.data?.snapshots.filter(s=>s.data_kind !== "fixture"))?.id || "";
  const snapshot = catalog.data?.snapshots.find(s=>s.id === id);
  const symbol = ticker || snapshot?.tickers[0] || "";
  const history = useQuery({queryKey:["admin","snapshot-history",id,symbol],
    queryFn:()=>adminApi.snapshotHistory(id,symbol), enabled:Boolean(snapshot && symbol && snapshot.data_kind !== "fixture")});
  return <section className="panel" aria-label="Lịch sử từ snapshot ETL" style={{marginBottom:24,overflowWrap:"anywhere"}}>
    <h2>Lịch sử đã kiểm tra · đầu vào backtest</h2>
    <p>Chọn snapshot bất biến để biểu đồ và backtest dùng cùng dữ liệu. Bảng giá cập nhật riêng theo nguồn SSI.</p>
    {catalog.isError && <p role="alert">Không tải được snapshot. Hãy kiểm tra PostgreSQL và API.</p>}
    {!catalog.isLoading && !snapshot && <p>Chưa có snapshot lịch sử SSI đầy đủ. Cần chạy ETL trước khi nghiên cứu.</p>}
    <label>Snapshot lịch sử
      <select style={{width:"100%",maxWidth:"100%"}} aria-label="Snapshot lịch sử" value={id} onChange={e=>{setChoice(e.target.value);setTicker("");}}>
        {!id && <option value="">Chưa có snapshot SSI</option>}
        {catalog.data?.snapshots.filter(s=>s.data_kind!=="fixture").map(s=><option key={s.id} value={s.id}>{new Date(s.as_of).toLocaleString("vi-VN")} · {s.tickers.length} mã · {s.row_count?.toLocaleString("vi-VN")??"—"} dòng · {s.id}</option>)}
      </select>
    </label>
    {snapshot && <>
      <p>{snapshot.label} · {snapshot.tickers.length} mã có lịch sử · thời điểm ghi nhận {new Date(snapshot.as_of).toLocaleString("vi-VN")}</p>
      {!!snapshot.no_data_symbols?.length&&<p>{snapshot.no_data_symbols.length} mã được nguồn xác nhận chưa có lịch sử trong phạm vi.</p>}
      {!!snapshot.rejected_count&&<p role="alert">Đã cách ly {snapshot.rejected_count} dòng sai từ nguồn ở {snapshot.quality_warning_symbols?.join(", ")}. Lịch sử có thể thiếu phiên.</p>}
      <label>Mã trong snapshot <select aria-label="Mã trong snapshot" value={symbol} onChange={e=>setTicker(e.target.value)}>
        {snapshot.tickers.map(t=><option key={t}>{t}</option>)}
      </select></label>
      {history.isLoading && <p>Đang tải lịch sử đã lưu…</p>}
      {history.isError && <p role="alert">Không đọc được mã trong snapshot đã chọn. Không thay bằng dữ liệu live hoặc mẫu.</p>}
      {history.data && <>
        <p>{history.data.bars.length} phiên · {history.data.bars[0]?.timestamp.slice(0,10)} → {history.data.bars.at(-1)?.timestamp.slice(0,10)}</p>
        <MarketChart key={`${id}:${symbol}`} bars={history.data.bars} />
      </>}
      <details><summary>Nguồn và giới hạn sử dụng</summary>
        <p>Snapshot: {snapshot.id}</p><p>SHA-256: {snapshot.content_hash}</p>
        <p>{snapshot.replay_notice}</p>
      </details>
    </>}
    <details><summary>Nhật ký ETL thị trường gần đây</summary>
      {receipts.isError && <p role="alert">Không tải được nhật ký ETL.</p>}
      {receipts.data?.runs.length===0 && <p>Chưa có lượt ETL được ghi nhận.</p>}
      <ul>{receipts.data?.runs.map(run=><li key={run.id}>
        <strong>{states[run.status] || run.status}</strong> · {new Date(run.started_at).toLocaleString("vi-VN")} · {run.requested_tickers.length} mã
        <p>Nhận {run.received_count}; hợp lệ {run.accepted_count}; loại {run.rejected_count}; trùng {run.duplicate_count}; ghi mới {run.bars_inserted}.</p>
        <p>Snapshot: {run.snapshot_id || "Không công bố"}{run.error_code && ` · ${run.error_code}`}</p>
        {Object.entries(run.quality).filter(([,v])=>v.status!=="accepted").map(([t,v])=><p key={t}>{t}: {v.reason ? reasons[v.reason] || v.reason : "Thiếu dữ liệu"}.</p>)}
      </li>)}</ul>
    </details>
  </section>;
}
