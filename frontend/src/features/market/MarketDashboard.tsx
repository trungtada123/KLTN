import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";

import { marketApi } from "../../api/marketApi";
import type { MarketItem } from "../../types/api";
import { POPULAR_COMPANY_NAMES, POPULAR_SECTORS, POPULAR_SYMBOLS } from "./popularSymbols";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });

export function MarketDashboard() {
  const [search, setSearch] = useState("");
  const session = useQuery({ queryKey: ["ssi-fcdata-session"], queryFn: marketApi.startFcdataSession, staleTime: 8 * 60_000, retry: 1 });
  const live = useQuery({ queryKey: ["ssi-securities", session.data?.session_id], queryFn: () => marketApi.ssiSecurities(session.data!.session_id), enabled: Boolean(session.data?.session_id), refetchInterval: 60_000, retry: 1 });
  const liveQuotes = useQuery({ queryKey: ["ssi-quotes", session.data?.session_id], queryFn: () => marketApi.ssiQuotes(session.data!.session_id), enabled: Boolean(session.data?.session_id), refetchInterval: 60_000, retry: 1 });
  const query = useQuery({ queryKey: ["market-universe"], queryFn: marketApi.universe, refetchInterval: 30_000, enabled: !session.isSuccess });
  const quotes = useQuery({ queryKey: ["market-quotes"], queryFn: marketApi.quotes, refetchInterval: 10_000, enabled: !session.isSuccess });
  const liveByTicker = useMemo(() => new Map([...(quotes.data?.events ?? []), ...(liveQuotes.data?.items ?? [])].map((event) => [event.ticker, event])), [quotes.data, liveQuotes.data]);
  const items = useMemo<MarketItem[]>(() => (live.data?.items ?? query.data?.items ?? []).slice(0, 50).sort((a, b) => POPULAR_SYMBOLS.indexOf(a.ticker as typeof POPULAR_SYMBOLS[number]) - POPULAR_SYMBOLS.indexOf(b.ticker as typeof POPULAR_SYMBOLS[number])).map((item): MarketItem => {
    const live = liveByTicker.get(item.ticker);
    return { ...item, company_name: POPULAR_COMPANY_NAMES[item.ticker] ?? item.company_name, sector: POPULAR_SECTORS[item.ticker] ?? item.sector, ...(live ? { price: Number(live.price), volume: Number(live.volume), change_pct: Number((live as { change_pct?: number }).change_pct ?? 0) } : { price: 0, volume: 0, change_pct: 0 }) };
  }).filter((item) => `${item.ticker} ${item.company_name}`.toLowerCase().includes(search.toLowerCase())), [query.data, live.data, liveByTicker, search]);
  const totalVolume = items.reduce((sum, item) => sum + Number(item.volume || 0), 0);
  const updatedAt = liveQuotes.data?.as_of ? new Date(liveQuotes.data.as_of).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" }) : "—";
  return <main className="page-shell dashboard-page">
    <div className="page-heading"><div><p className="eyebrow">SSI FCData / market</p><h1>Market pulse</h1><p className="muted">{live.isSuccess ? `${items.length} mã từ security master SSI.` : "Đang kết nối dữ liệu SSI..."}{liveQuotes.data?.as_of ? ` Cập nhật ${new Date(liveQuotes.data.as_of).toLocaleTimeString("vi-VN")}.` : ""}</p></div><span className="status-pill"><span className="status-dot" />{live.isSuccess ? "ssi-fcdata · live" : session.isError ? "SSI chưa sẵn sàng" : "đang xác thực"}</span></div>
    <section className="market-overview" aria-label="Tổng quan thị trường"><div className="overview-card overview-primary"><span>Universe</span><strong>{items.length}<small>/ 50 mã</small></strong><em>Danh sách cổ phiếu phổ biến</em></div><div className="overview-card"><span>Kết nối</span><strong>{live.isSuccess ? "Live" : "—"}</strong><em>{live.isSuccess ? "Dữ liệu từ SSI FCData" : "Đang xác thực"}</em></div><div className="overview-card"><span>Thanh khoản</span><strong>{totalVolume ? money.format(totalVolume) : "—"}</strong><em>Tổng khối lượng phiên</em></div><div className="overview-card"><span>Cập nhật cuối</span><strong>{updatedAt}</strong><em>Giờ Việt Nam</em></div></section>
    <section className="toolbar"><label className="search-field"><span>Tìm mã</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="FPT, VCB..." /></label><span className="muted">{items.length} / 50 mã</span></section>
    {(session.isError || live.isError || liveQuotes.isError) && <p className="error-banner">Không thể tải dữ liệu SSI market. Kiểm tra cấu hình FCData trên backend.</p>}
    <section className="table-wrap"><table><thead><tr><th>Mã</th><th>Doanh nghiệp</th><th>Ngành</th><th className="number">Giá gần nhất</th><th className="number">1 ngày</th><th className="number">Khối lượng</th></tr></thead><tbody>{items.map((item) => { const change = Number(item.change_pct); return <tr key={item.ticker}><td><Link className="ticker-link" to={`/asset/${item.ticker}`}>{item.ticker}</Link><small>{item.exchange}</small></td><td>{item.company_name}</td><td>{item.sector}</td><td className="number">{money.format(Number(item.price))}</td><td className={`number ${change >= 0 ? "positive" : "negative"}`}>{change >= 0 ? "+" : ""}{change.toFixed(2)}%</td><td className="number">{money.format(Number(item.volume))}</td></tr>; })}</tbody></table></section>
  </main>;
}
