import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { marketApi } from "../../api/marketApi";
import { MarketChart } from "../../components/MarketChart";
import { marketDate, marketNumber, marketPercent, marketQuoteSource, marketTime } from "../market/marketPresentation";
import { MessageSquare, ArrowLeft } from "lucide-react";
import { CHART_RANGES, rangeBars, selectedChartRange, type ChartRange } from "./chartRange";

const technicalLabels: Record<string,string> = {sma20:"SMA 20 (đồng/cp)",sma50:"SMA 50 (đồng/cp)",sma200:"SMA 200 (đồng/cp)",rsi14:"RSI Wilder · 14 phiên",macd:"MACD (đồng/cp)",signal:"Tín hiệu MACD (đồng/cp)",return_1d:"Thay đổi giá đóng cửa",volatility20:"Biến động 20 phiên (%/năm)"};
const historyLabels: Record<string,string> = {ready:"Có lịch sử",no_data:"Nguồn chưa có phiên hợp lệ",retry:"Đang thử lại",pending:"Chờ nạp"};

function direction(value: number | null | undefined) {
  return value && value > 0 ? "asset-price-up" : value && value < 0 ? "asset-price-down" : "";
}

export function FullMarketAssetPage(){
  const {ticker="FPT"}=useParams();
  const [params,setParams]=useSearchParams();
  const snapshotId=params.get("snapshot")||"";
  const chartRange=selectedChartRange(params.get("range"));
  const navigate=useNavigate();
  const data=useQuery({queryKey:["market-full-history",ticker],queryFn:()=>marketApi.fullHistory(ticker),refetchInterval:60_000});
  const item=data.data;
  const pinned=useQuery({queryKey:["snapshot-history",snapshotId,ticker],queryFn:()=>marketApi.snapshotHistory(snapshotId,ticker),enabled:!!snapshotId,retry:false});
  const history=snapshotId?(pinned.data?.bars??[]):(item?.bars??[]);
  const bars=rangeBars(history,chartRange);
  const setChartRange = (range: ChartRange) => {
    const updated = new URLSearchParams(params);
    updated.set("range", range.toLowerCase());
    setParams(updated, { replace: true, preventScrollReset: true });
  };
  return <main className="page-shell asset-page concept-page concept-asset-page">
    <Link className="asset-back-link" to="/market"><ArrowLeft size={16}/> Toàn thị trường</Link>
    <header className="concept-page-heading"><div><p className="concept-eyebrow">Dữ liệu nguồn SSI đã lưu</p><h1>{ticker}</h1><p>{item?.company_name} · {item?.exchange} · {item?.asset_type}</p></div>
      <button className="primary-button" onClick={()=>navigate("/chat",{state:{question:`Phân tích dữ liệu hiện có của ${ticker}, nêu rõ nguồn và thời điểm.`}})}><MessageSquare size={17}/> Hỏi về mã này</button>
    </header>
    {data.isLoading&&<p>Đang đọc dữ liệu đã lưu…</p>}
    {data.isError&&<div className="notice error" role="alert"><p>Chưa đọc được mã từ kho thị trường. Hãy kiểm tra mã hoặc trạng thái thu thập.</p><button className="secondary-button" onClick={()=>void data.refetch()}>Thử lại</button></div>}
    {item&&<>
      <dl className="concept-asset-metrics">
        <div><dt>Giá nguồn (đồng/cp)</dt><dd>{marketNumber(item.quote.price)}</dd></div>
        <div><dt>{item.quote.channel==="ssi_v3_minute_close"?"Khối lượng trong phút (cp)":"Khối lượng phiên (cp)"}</dt><dd>{marketNumber(item.quote.volume)}</dd></div>
        <div><dt>So với tham chiếu SSI</dt><dd className={direction(item.quote.change_reference_pct)}>{marketPercent(item.quote.change_reference_pct)}</dd>
          <small>{item.quote.reference_price != null ? `Tham chiếu ${marketNumber(item.quote.reference_price)} đồng/cp` : "Chưa có tham chiếu SSI cùng phiên"}</small></div>
        <div><dt>So với đóng cửa trước</dt><dd className={direction(item.quote.change_previous_close_pct)}>{marketPercent(item.quote.change_previous_close_pct)}</dd>
          <small>{item.quote.previous_close_date ? `Phiên ${marketDate(item.quote.previous_close_date)} · ${marketNumber(item.quote.previous_close)} đồng/cp` : "Chưa có giá đóng cửa trước"}</small></div>
      </dl>
      <p className="asset-source-line">{marketQuoteSource(item.quote.channel)} · Thời điểm nguồn: {marketTime(item.quote.event_time)}</p>
      <p>Trạng thái lịch sử: {historyLabels[item.history_status]??item.history_status}. {item.error_code&&`Mã lỗi: ${item.error_code}.`} {item.note}</p>
    </>}
    {(item||snapshotId)&&<>
      {!!(snapshotId?pinned.data?.snapshot.rejected_count:item?.quality?.rejected_count)&&<p role="alert">Đã cách ly {snapshotId?pinned.data?.snapshot.rejected_count:item?.quality?.rejected_count} dòng sai từ nguồn. Lịch sử có thể thiếu phiên.</p>}
      {snapshotId&&<div className="notice"><p>Biểu đồ đang ghim theo snapshot đã chọn; báo giá phía trên được cập nhật riêng.</p><Link to={`/asset/${encodeURIComponent(ticker)}`}>Về lịch sử hiện tại</Link></div>}
      {bars.length>0?<section className="panel">
        <div className="panel-heading">
          <h2>{snapshotId?"Lịch sử snapshot đã chọn":"Lịch sử các phiên đã đóng"}</h2>
          <div className="chart-range-controls" role="group" aria-label="Khoảng thời gian biểu đồ">
            {CHART_RANGES.map(({ key, label }) => <button key={key} type="button" className={chartRange === key ? "active" : ""}
              onClick={() => setChartRange(key)} aria-pressed={chartRange === key}>{label}</button>)}
          </div>
        </div>
        <p className="asset-source-line">{bars.length} nến trong khoảng xem</p>
        <MarketChart key={`${ticker}:${snapshotId}`} bars={bars} smaHistory={history}/>
        <details><summary>Nguồn dữ liệu của biểu đồ</summary>{snapshotId?<><p>Snapshot: {pinned.data?.dataset_snapshot_id}</p><p>SHA-256: {pinned.data?.snapshot.content_hash}</p><p>{pinned.data?.snapshot.replay_notice}</p></>:<><p>Revision: {item?.revision_id} · Thu thập: {marketTime(item?.last_success_at)}</p><p>Nhận báo giá: {marketTime(item?.quote.available_at)}</p></>}</details></section>:<section className="panel"><h2>{snapshotId?"Chưa đọc được snapshot đã chọn":"Chưa có phiên lịch sử hợp lệ"}</h2><p>{snapshotId?(pinned.isPending?"Đang tải đúng dữ liệu đã chọn…":"Không thể đọc mã trong snapshot này. Không thay bằng lịch sử hiện tại hoặc dữ liệu mẫu."):"Hệ thống sẽ tiếp tục nạp/thử lại. Không tạo giá hoặc số liệu thay thế."}</p>{snapshotId&&pinned.isError&&<button className="secondary-button" onClick={()=>void pinned.refetch()}>Thử đọc lại snapshot</button>}</section>}
    </>}
    {item&&<>
      {!snapshotId&&item.technicals&&<section className="panel"><h2>Chỉ báo theo phiên đã đóng</h2><p>Phiên chỉ báo {marketDate(item.technical_as_of)}.</p>
        <dl className="concept-asset-metrics">{Object.entries(item.technicals)
          .filter(([key,value]) => value != null || (key !== "macd" && key !== "signal"))
          .map(([key,value])=><div key={key}><dt>{technicalLabels[key]??key}</dt><dd>{key==="return_1d" || key==="volatility20" ? marketPercent(value) : marketNumber(value)}</dd></div>)}</dl>
        {item.technicals.macd == null && <p>MACD cần ít nhất 26 nến đóng cửa.</p>}
        {item.technicals.signal == null && <p>Đường tín hiệu MACD cần ít nhất 34 nến đóng cửa.</p>}
      </section>}
      {!snapshotId&&history.length>0&&<section className="panel"><h2>Thanh khoản 20 phiên</h2>
        {item.liquidity_20 ? <>
          <p>Phiên {marketDate(item.liquidity_20.trading_date)} so với bình quân 20 phiên có dữ liệu liền trước.</p>
          <dl className="concept-asset-metrics">
            <div><dt>Khối lượng phiên (cp)</dt><dd>{marketNumber(item.liquidity_20.session_volume)}</dd></div>
            <div><dt>Bình quân 20 phiên (cp)</dt><dd>{marketNumber(item.liquidity_20.average_previous_20)}</dd></div>
            <div><dt>So với bình quân</dt><dd>{item.liquidity_20.relative_volume == null ? "—" : `${marketNumber(item.liquidity_20.relative_volume)} lần`}</dd></div>
          </dl>
        </> : <p>Cần 21 nến đóng cửa để so sánh phiên mới nhất với bình quân 20 phiên trước.</p>}
      </section>}
    </>}
  </main>;
}
