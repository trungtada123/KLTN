import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { marketApi } from "../../api/marketApi";
import { MarketChart } from "../../components/MarketChart";
import { marketNumber, marketTime } from "../market/marketPresentation";
import { MessageSquare, ArrowLeft, ArrowRight } from "lucide-react";
import { CHART_RANGES, rangeBars, selectedChartRange, type ChartRange } from "./chartRange";

const technicalLabels: Record<string,string> = {sma20:"Trung bình 20 phiên",sma50:"Trung bình 50 phiên",sma200:"Trung bình 200 phiên",rsi14:"RSI · 14 phiên",macd:"MACD",signal:"Đường tín hiệu",return_1d:"Thay đổi 1 phiên (%)",volatility20:"Biến động 20 phiên"};
const historyLabels: Record<string,string> = {ready:"Có lịch sử",no_data:"Nguồn chưa có phiên hợp lệ",retry:"Đang thử lại",pending:"Chờ nạp"};

export function FullMarketAssetPage(){
  const {ticker="FPT"}=useParams();
  const [params,setParams]=useSearchParams();
  const snapshotId=params.get("snapshot")||"";
  const chartRange=selectedChartRange(params.get("range"));
  const navigate=useNavigate();
  const data=useQuery({queryKey:["market-full-history",ticker],queryFn:()=>marketApi.fullHistory(ticker),refetchInterval:10000});
  const item=data.data;
  const pinned=useQuery({queryKey:["snapshot-history",snapshotId,ticker],queryFn:()=>marketApi.snapshotHistory(snapshotId,ticker),enabled:!!snapshotId,retry:false});
  const bars=rangeBars(snapshotId?(pinned.data?.bars??[]):(item?.bars??[]),chartRange);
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
      <dl className="concept-backtest-summary"><div><dt>Giá nguồn</dt><dd>{marketNumber(item.quote.price)}</dd></div>
        <div><dt>Khối lượng</dt><dd>{marketNumber(item.quote.volume)}</dd></div><div><dt>Thay đổi %</dt><dd className={item.quote.change_pct!=null&&item.quote.change_pct>0?"asset-price-up":item.quote.change_pct!=null&&item.quote.change_pct<0?"asset-price-down":""}>{item.quote.change_pct!=null&&item.quote.change_pct>0?"+":""}{marketNumber(item.quote.change_pct)}</dd></div>
        <div><dt>Phiên trên biểu đồ</dt><dd>{bars.length}</dd></div></dl>
      <p className="asset-source-line">{item.quote.channel==="historical_close"?"Giá đóng cửa đã lưu":item.quote.channel==="ssi_v3_trade"?"Giao dịch realtime đã nhận":item.quote.channel??"Chưa có báo giá"} · Thời điểm nguồn: {marketTime(item.quote.event_time)}</p>
      <p>Trạng thái lịch sử: {historyLabels[item.history_status]??item.history_status}. {item.error_code&&`Mã lỗi: ${item.error_code}.`} {item.note}</p>
      {!!(snapshotId?pinned.data?.snapshot.rejected_count:item.quality?.rejected_count)&&<p role="alert">Đã cách ly {snapshotId?pinned.data?.snapshot.rejected_count:item.quality?.rejected_count} dòng sai từ nguồn. Lịch sử có thể thiếu phiên.</p>}
      {snapshotId&&<div className="notice"><p>Biểu đồ đang ghim theo snapshot đã chọn; báo giá phía trên được cập nhật riêng.</p><Link to={`/asset/${encodeURIComponent(ticker)}`}>Về lịch sử hiện tại</Link></div>}
      {bars.length>0?<section className="panel">
        <div className="panel-heading">
          <h2>{snapshotId?"Lịch sử snapshot đã chọn":"Lịch sử các phiên đã đóng"}</h2>
          <div className="chart-range-controls" role="group" aria-label="Khoảng thời gian biểu đồ">
            {CHART_RANGES.map(({ key, label }) => <button key={key} type="button" className={chartRange === key ? "active" : ""}
              onClick={() => setChartRange(key)} aria-pressed={chartRange === key}>{label}</button>)}
          </div>
        </div>
        <MarketChart key={`${ticker}:${snapshotId}`} bars={bars}/>
        <details><summary>Nguồn dữ liệu của biểu đồ</summary>{snapshotId?<><p>Snapshot: {pinned.data?.dataset_snapshot_id}</p><p>SHA-256: {pinned.data?.snapshot.content_hash}</p><p>{pinned.data?.snapshot.replay_notice}</p></>:<><p>Revision: {item.revision_id} · Thu thập: {marketTime(item.last_success_at)}</p><p>Nhận báo giá: {marketTime(item.quote.available_at)}</p></>}<Link to={snapshotId?`/backtest?snapshot=${encodeURIComponent(snapshotId)}&tickers=${encodeURIComponent(ticker)}`:"/backtest"}>Mở kiểm thử chiến lược <ArrowRight size={14}/></Link></details></section>:<section className="panel"><h2>{snapshotId?"Chưa đọc được snapshot đã chọn":"Chưa có phiên lịch sử hợp lệ"}</h2><p>{snapshotId?(pinned.isPending?"Đang tải đúng dữ liệu đã chọn…":"Không thể đọc mã trong snapshot này. Không thay bằng lịch sử hiện tại hoặc dữ liệu mẫu."):"Hệ thống sẽ tiếp tục nạp/thử lại. Không tạo giá hoặc số liệu thay thế."}</p>{snapshotId&&pinned.isError&&<button className="secondary-button" onClick={()=>void pinned.refetch()}>Thử đọc lại snapshot</button>}</section>}
      {!snapshotId&&item.technicals&&<section className="panel"><h2>Chỉ báo theo phiên đã đóng</h2><p>Phiên chỉ báo: {marketTime(item.technical_as_of)}.</p>
        <dl className="concept-backtest-summary">{Object.entries(item.technicals).map(([key,value])=><div key={key}><dt title={key}>{technicalLabels[key]??key}</dt><dd>{marketNumber(value)}</dd></div>)}</dl></section>}
    </>}
  </main>;
}
