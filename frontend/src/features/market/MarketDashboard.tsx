import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import {
  TrendingUp,
  Search,
  X,
  Layers,
  Wifi,
  Clock,
  ArrowUpRight,
  ArrowDownRight,
  ShieldAlert
} from "lucide-react";

import { marketApi } from "../../api/marketApi";
import type { MarketItem } from "../../types/api";
import { POPULAR_COMPANY_NAMES, POPULAR_SECTORS, POPULAR_SYMBOLS } from "./popularSymbols";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });

const SECTORS = [
  "Tất cả",
  "Ngân hàng",
  "Chứng khoán",
  "Bất động sản",
  "Công nghệ",
  "Bán lẻ",
  "Vật liệu xây dựng",
  "Thực phẩm và đồ uống",
  "Dầu khí và năng lượng",
  "Hóa chất và phân bón",
  "Công nghiệp",
];

export function MarketDashboard() {
  const [search, setSearch] = useState("");
  const [selectedSector, setSelectedSector] = useState("Tất cả");

  const session = useQuery({
    queryKey: ["ssi-fcdata-session"],
    queryFn: marketApi.startFcdataSession,
    staleTime: 8 * 60_000,
    retry: 1,
  });
  const live = useQuery({
    queryKey: ["ssi-securities", session.data?.session_id],
    queryFn: () => marketApi.ssiSecurities(session.data!.session_id),
    enabled: Boolean(session.data?.session_id),
    refetchInterval: 60_000,
    retry: 1,
  });
  const liveQuotes = useQuery({
    queryKey: ["ssi-quotes", session.data?.session_id],
    queryFn: () => marketApi.ssiQuotes(session.data!.session_id),
    enabled: Boolean(session.data?.session_id),
    refetchInterval: 60_000,
    retry: 1,
  });
  const liveByTicker = useMemo(
    () =>
      new Map(
        [...(liveQuotes.data?.items ?? [])].map(
          (event) => [event.ticker, event],
        ),
      ),
    [liveQuotes.data],
  );

  const items = useMemo<MarketItem[]>(
    () =>
      (live.data?.items ?? [])
        .slice(0, 50)
        .sort(
          (a, b) =>
            POPULAR_SYMBOLS.indexOf(a.ticker as (typeof POPULAR_SYMBOLS)[number]) -
            POPULAR_SYMBOLS.indexOf(b.ticker as (typeof POPULAR_SYMBOLS)[number]),
        )
        .map((item): MarketItem => {
          const live = liveByTicker.get(item.ticker);
          const livePrice = Number(live?.price);
          const liveVolume = Number(live?.volume);
          const rawLiveChange = (live as { change_pct?: number } | undefined)?.change_pct;
          const liveChange = Number(rawLiveChange);
          const hasLiveQuote = Number.isFinite(livePrice) && livePrice > 0;
          const hasLiveChange = Number.isFinite(liveChange);
          return {
            ...item,
            company_name: POPULAR_COMPANY_NAMES[item.ticker] ?? item.company_name,
            sector: POPULAR_SECTORS[item.ticker] ?? item.sector,
            price: hasLiveQuote ? livePrice : Number.NaN,
            volume: hasLiveQuote && Number.isFinite(liveVolume) ? liveVolume : Number.NaN,
            change_pct: hasLiveChange ? liveChange : Number.NaN,
          };
        })
        .filter((item) => {
          const matchesSearch = `${item.ticker} ${item.company_name}`
            .toLowerCase()
            .includes(search.toLowerCase());
          const matchesSector =
            selectedSector === "Tất cả" || item.sector === selectedSector;
          return matchesSearch && matchesSector;
        }),
    [live.data, liveByTicker, search, selectedSector],
  );

  const totalVolume = items.reduce((sum, item) => sum + Number(item.volume || 0), 0);
  const breadth = useMemo(() => {
    return items.reduce(
      (summary, item) => {
        const change = Number(item.change_pct);
        if (!Number.isFinite(change) || change === 0) summary.ref += 1;
        else if (change > 0) summary.up += 1;
        else summary.down += 1;
        return summary;
      },
      { up: 0, down: 0, ref: 0 },
    );
  }, [items]);
  const updatedAt = liveQuotes.data?.as_of
    ? new Date(liveQuotes.data.as_of).toLocaleTimeString("vi-VN", {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
    : "—";

  return (
    <main className="page-shell dashboard-page">
      <div className="page-heading">
        <div>
          <h1>Bảng giá Thị trường</h1>
          <p className="muted">
            {live.isSuccess
              ? `Theo dõi 50 mã cổ phiếu thanh khoản hàng đầu thị trường chứng khoán Việt Nam.`
              : "Đang khởi tạo kết nối SSI FCData..."}
            {liveQuotes.data?.as_of
              ? ` Cập nhật lúc ${new Date(liveQuotes.data.as_of).toLocaleTimeString("vi-VN")}.`
              : ""}
          </p>
        </div>
        <span className={`status-pill ${session.isError ? "warning" : ""}`}>
          <span className="status-dot" />
          {live.isSuccess
            ? "SSI FCData đang cập nhật"
            : session.isError
            ? "SSI chưa sẵn sàng"
            : "Đang xác thực"}
        </span>
      </div>

      <section className="market-overview" aria-label="Tổng quan thị trường">
        <div className="overview-card overview-primary">
          <span>
            <Layers size={15} /> Universe
          </span>
          <strong>
            {items.length}
            <small>/ 50 mã</small>
          </strong>
          <em>Universe SSI đang theo dõi</em>
          <div className="market-breadth" aria-label="Độ rộng thị trường">
            <span className="price-up">{breadth.up} tăng</span>
            <span className="price-ref">{breadth.ref} tham chiếu</span>
            <span className="price-down">{breadth.down} giảm</span>
          </div>
        </div>

        <div className="overview-card">
          <span>
            <Wifi size={15} /> Trạng thái
          </span>
          <strong>{live.isSuccess ? "Live Stream" : "Đang kết nối"}</strong>
          <em>{live.isSuccess ? "Dữ liệu thời gian thực SSI" : "Đang xác thực phiên"}</em>
        </div>

        <div className="overview-card">
          <span>
            <TrendingUp size={15} /> Tổng khối lượng
          </span>
          <strong>{totalVolume ? money.format(totalVolume) : "—"}</strong>
          <em>Khối lượng cổ phiếu giao dịch</em>
        </div>

        <div className="overview-card">
          <span>
            <Clock size={15} /> Cập nhật phiên
          </span>
          <strong>{updatedAt}</strong>
          <em>Giờ thị trường Việt Nam</em>
        </div>
      </section>

      <section className="market-controls" aria-label="Bộ lọc bảng giá">
        <div>
          <p className="section-kicker"><TrendingUp size={14} /> Bảng điện theo dõi</p>
          <p className="muted">Giá và khối lượng lấy trực tiếp từ phiên SSI FCData hiện tại.</p>
        </div>
        <span className="market-updated">{updatedAt === "—" ? "Đang chờ dữ liệu" : `Cập nhật ${updatedAt}`}</span>
      </section>

      <section className="toolbar-section">
        <div className="sector-tabs">
          {SECTORS.map((sector) => (
            <button
              key={sector}
              type="button"
              className={`sector-tab-btn ${selectedSector === sector ? "active" : ""}`}
              onClick={() => setSelectedSector(sector)}
            >
              {sector}
            </button>
          ))}
        </div>

        <div className="toolbar">
          <div className="search-field-modern">
            <Search />
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Tìm theo mã hoặc tên (FPT, VCB, Vinamilk...)"
            />
            {search && (
              <button
                type="button"
                className="clear-search-btn"
                onClick={() => setSearch("")}
                aria-label="Clear search"
              >
                <X size={16} />
              </button>
            )}
          </div>
          <span className="muted" style={{ fontWeight: 600 }}>
            Hiển thị <strong>{items.length}</strong> cổ phiếu
          </span>
        </div>
      </section>

      {(session.isError || live.isError || liveQuotes.isError) && (
        <div className="notice warning">
          <ShieldAlert size={18} />
          <span>
            Không thể tải đầy đủ dữ liệu thị trường trực tiếp từ SSI FCData. Không dùng dữ liệu giả; hãy kiểm tra phiên xác thực và thử tải lại.
          </span>
        </div>
      )}

      <section className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Mã CK</th>
              <th>Doanh nghiệp</th>
              <th>Ngành</th>
              <th className="number">Giá gần nhất</th>
              <th className="number">Biến động (1D)</th>
              <th className="number">Khối lượng GD</th>
              <th style={{ textAlign: "right", paddingRight: 24 }}>Chi tiết</th>
            </tr>
          </thead>
          <tbody>
            {items.length === 0 ? (
              <tr>
                <td colSpan={7} style={{ textAlign: "center", padding: "48px 24px" }}>
                  <p className="muted">Không tìm thấy mã cổ phiếu nào phù hợp với bộ lọc.</p>
                </td>
              </tr>
            ) : (
              items.map((item) => {
                const change = Number(item.change_pct);
                const isPositive = change > 0;
                const isNegative = change < 0;
                const isCeiling = change >= 6.8;
                const isFloor = change <= -6.8;

                const pillClass = isCeiling
                  ? "ceiling"
                  : isFloor
                  ? "floor"
                  : isPositive
                  ? "up"
                  : isNegative
                  ? "down"
                  : "ref";

                return (
                  <tr key={item.ticker}>
                    <td>
                      <div className="ticker-cell">
                        <Link className="ticker-link" to={`/asset/${item.ticker}`}>
                          {item.ticker}
                        </Link>
                        <span className="exchange-badge">{item.exchange}</span>
                      </div>
                    </td>
                    <td>
                      <strong style={{ color: "var(--ink)", fontWeight: 600 }}>
                        {item.company_name}
                      </strong>
                    </td>
                    <td>
                      <span
                        style={{
                          fontSize: "0.78rem",
                          padding: "3px 8px",
                          background: "#f1f5f9",
                          borderRadius: "4px",
                          color: "var(--ink-secondary)",
                          fontWeight: 500,
                        }}
                      >
                        {item.sector}
                      </span>
                    </td>
                    <td className="number">
                      <strong style={{ fontSize: "0.98rem", color: "var(--ink)" }}>
                        {Number.isFinite(Number(item.price)) ? `${money.format(Number(item.price))} đ` : "—"}
                      </strong>
                    </td>
                    <td className="number">
                      <span className={`price-pill ${pillClass}`}>
                        {isPositive && <ArrowUpRight size={13} />}
                        {isNegative && <ArrowDownRight size={13} />}
                        {Number.isFinite(change) ? `${isPositive ? "+" : ""}${change.toFixed(2)}%` : "—"}
                      </span>
                    </td>
                    <td className="number">
                      <span style={{ color: "var(--ink-secondary)", fontWeight: 500 }}>
                        {Number.isFinite(Number(item.volume)) ? money.format(Number(item.volume)) : "—"}
                      </span>
                    </td>
                    <td style={{ textAlign: "right", paddingRight: 20 }}>
                      <Link
                        to={`/asset/${item.ticker}`}
                        className="secondary-button"
                        style={{
                          padding: "5px 10px",
                          fontSize: "0.76rem",
                          borderRadius: "6px",
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 4,
                        }}
                      >
                        <span>Phân tích</span>
                        <ArrowUpRight size={12} />
                      </Link>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </section>
    </main>
  );
}
