import { useEffect, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowDownRight, ArrowUpRight, Search, SlidersHorizontal } from "lucide-react";
import { Link } from "react-router";
import { marketApi } from "../../api/marketApi";

import { marketNumber, marketQuoteSource, marketTime } from "./marketPresentation";
export { marketNumber, marketTime } from "./marketPresentation";
const histories:Record<string,string>={ready:"Có lịch sử",no_data:"Nguồn không có phiên hợp lệ",retry:"Đang thử lại",pending:"Chờ nạp"};
const streams:Record<string,string>={connected_idle:"Đã kết nối, chưa có giá mới",streaming:"Đang nhận frame giá",connecting:"Đang kết nối",retrying_or_scope_denied:"Đang thử lại hoặc thiếu quyền",not_connected:"Chưa kết nối",stopped:"Đã dừng"};

export function FullMarketDashboard(){
  const [search,setSearch]=useState("");
  const [query,setQuery]=useState("");
  const [board,setBoard]=useState("");
  const [offset,setOffset]=useState(0);
  useEffect(()=>{const timer=setTimeout(()=>{setQuery(search);setOffset(0);},250);return()=>clearTimeout(timer);},[search]);
  const status=useQuery({queryKey:["market-full-status"],queryFn:marketApi.fullStatus,refetchInterval:3000});
  const list=useQuery({queryKey:["market-full-list",query,board,offset],queryFn:()=>marketApi.fullInstruments({search:query,board,offset,limit:50}),refetchInterval:60_000,placeholderData:keepPreviousData});
  const state=status.data;
  const total=list.data?.total??0;
  return <main className="page-shell dashboard-page concept-page concept-market-page">
    <header className="concept-page-heading"><div><p className="concept-eyebrow">SSI · Cổ phiếu HOSE / HNX / UPCOM</p>
      <h1>Thị trường cổ phiếu</h1><p className="concept-page-subtitle">Theo dõi giá, tìm doanh nghiệp và nghiên cứu trên lịch sử đã kiểm chứng.</p></div>
    </header>
    <section className="market-overview" aria-label="Phạm vi dữ liệu thị trường">
      <div className="market-source-strip"><span className={`market-connection-dot${state?.stream_state==="streaming"?" receiving":""}`} aria-hidden="true"/><strong>{streams[state?.stream_state??""]??state?.stream_state??"Đang kiểm tra kết nối"}</strong><span>Giá mới nhất nhận: {marketTime(state?.last_trade_at)}</span><span>{marketNumber(state?.expected_count)} cổ phiếu · HOSE / HNX / UPCOM</span></div>
      {state?.discovery_state === "limited" && <p role="status">
        SSI chưa cung cấp đủ phân loại mã. {state.discovery_basis
          ? "Bộ thu chỉ cập nhật các mã đối chiếu được trong danh sách cổ phiếu đã xác minh"
          : "Đang chờ đối chiếu lại danh sách cổ phiếu đã xác minh"}
        {state.universe_published_at && ` (công bố lúc ${marketTime(state.universe_published_at)})`}.
        Thống kê toàn thị trường dùng bộ dữ liệu đã công bố gần nhất.
      </p>}
    </section>
    <section className="panel market-board-panel" aria-label="Bảng mã toàn thị trường" id="market-quotes">
      <div className="panel-heading"><div><p className="concept-eyebrow">Khám phá doanh nghiệp</p><h2>Mã và báo giá đã lưu</h2></div><span className="market-result-count">{marketNumber(total)} kết quả</span></div>
      <div className="market-toolbar">
        <div className="market-search-field"><Search size={18} aria-hidden="true"/><input type="search" aria-label="Tìm mã toàn thị trường" placeholder="Tìm mã hoặc tên doanh nghiệp…" value={search} onChange={e=>setSearch(e.target.value)}/></div>
        <label className="market-board-filter"><SlidersHorizontal size={16} aria-hidden="true"/> Sàn <select value={board} onChange={e=>{setBoard(e.target.value);setOffset(0);}} aria-label="Sàn thị trường"><option value="">Tất cả</option>
          {Object.keys(state?.boards??{}).map(b=><option key={b}>{b}</option>)}</select></label>
      </div>
      {(list.isError||status.isError)&&<div className="notice error" role="alert"><p>Không đọc được dữ liệu thị trường. Kiểm tra kết nối tới ứng dụng; dữ liệu đã lưu được giữ nguyên.</p><button className="secondary-button" onClick={()=>{void status.refetch();void list.refetch();}}>Thử lại</button></div>}
      {list.isLoading&&<p>Đang đọc dữ liệu đã lưu…</p>}
      {list.data?.items.length===0&&!list.isLoading&&<div className="market-empty-state"><Search size={24}/><h3>Chưa có mã khớp</h3><p>{query||board?"Thử mã khác hoặc bỏ bộ lọc để xem toàn thị trường.":"Nếu vừa khởi động lần đầu, hãy chờ hệ thống khám phá mã từ nguồn SSI."}</p>{(query||board)&&<button className="secondary-button" onClick={()=>{setSearch("");setQuery("");setBoard("");setOffset(0);}}>Xóa bộ lọc</button>}</div>}
      <p className="market-table-hint" id="market-table-hint">Giá theo đơn vị nguồn SSI. Mỗi dòng ghi rõ phiên và kênh; vuốt ngang để xem thêm cột.</p>
      <div className="table-wrap market-quotes-scroll" tabIndex={0} role="region" aria-label="Bảng giá cổ phiếu, cuộn ngang" aria-describedby="market-table-hint" aria-busy={list.isFetching}><table className="market-quotes-table"><thead><tr><th scope="col">Mã</th><th scope="col">Doanh nghiệp</th><th scope="col">Sàn</th><th scope="col" className="number">Giá nguồn</th><th scope="col" className="number">So tham chiếu SSI (%)</th><th scope="col" className="number">Khối lượng</th><th scope="col">Phiên / kênh</th><th scope="col">Lịch sử</th><th scope="col"><span className="sr-only">Hồ sơ</span></th></tr></thead>
        <tbody>{list.data?.items.map(item=><tr key={item.ticker}>
          <td><Link className="market-ticker-link" to={`/asset/${encodeURIComponent(item.ticker)}`}>{item.ticker}</Link><small className="market-ticker-type">Cổ phiếu</small><small className="market-mobile-company">{item.exchange}</small></td>
          <td className="market-company-cell">{item.company_name}</td><td><span className="market-exchange">{item.exchange}</span></td><td className="number market-price">{marketNumber(item.price)}</td><td className={`number ${item.change_reference_pct!=null&&item.change_reference_pct>0?"market-positive":item.change_reference_pct!=null&&item.change_reference_pct<0?"market-negative":""}`}><span className="market-change">{item.change_reference_pct!=null&&item.change_reference_pct!==0&&(item.change_reference_pct>0?<ArrowUpRight size={14}/>:<ArrowDownRight size={14}/>)}{item.change_reference_pct!=null&&item.change_reference_pct>0?"+":""}{marketNumber(item.change_reference_pct)}</span></td><td className="number">{marketNumber(item.volume)}{item.channel==="ssi_v3_minute_close"&&<small style={{display:"block"}}>Trong phút</small>}</td>
          <td>{marketTime(item.event_time)}<small style={{display:"block"}}>{marketQuoteSource(item.channel)}</small></td>
          <td>{histories[item.history_status]??item.history_status}<small style={{display:"block"}}>{item.history_rows} phiên {item.error_code&&`· ${item.error_code}`}</small>{!!item.rejected_count&&<small role="status">Đã cách ly {item.rejected_count} dòng sai từ nguồn</small>}</td>
          <td><Link className="market-profile-link" aria-label={`Hồ sơ ${item.ticker}`} to={`/asset/${encodeURIComponent(item.ticker)}`}><ArrowUpRight size={18}/></Link></td>
        </tr>)}</tbody></table></div>
      <div className="market-pagination">
        <button disabled={offset===0||list.isPlaceholderData} onClick={()=>setOffset(Math.max(0,offset-50))}>Trước</button>
        <span role="status">{total?offset+1:0}–{Math.min(offset+50,total)} / {marketNumber(total)} mã</span>
        <button disabled={offset+50>=total||list.isPlaceholderData} onClick={()=>setOffset(offset+50)}>Sau</button>
      </div>
    </section>
  </main>;
}
