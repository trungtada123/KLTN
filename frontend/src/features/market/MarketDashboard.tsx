import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import {
  TrendingUp,
  Search,
  X,
  ArrowUpRight,
  ArrowDownRight,
  ShieldAlert,
  Clock3,
} from "lucide-react";

import { marketApi } from "../../api/marketApi";
import type { MarketItem } from "../../types/api";
import { POPULAR_COMPANY_NAMES, POPULAR_SECTORS, POPULAR_SYMBOLS } from "./popularSymbols";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });
const DISPLAY_LIMIT = 50;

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
  const [updatedCells, setUpdatedCells] = useState<Set<string>>(() => new Set());
  const previousQuoteValues = useRef<Map<string, number | null> | null>(null);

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
    refetchInterval: 5_000,
    retry: 1,
  });
  const quoteSessionId = session.data?.session_id ?? null;
  const previousQuoteSession = useRef(quoteSessionId);
  const hasQuoteValueBaseline = useRef(false);
  const quoteHighlightTimeout = useRef<number | null>(null);
  useEffect(() => {
    if (previousQuoteSession.current !== quoteSessionId) {
      previousQuoteSession.current = quoteSessionId;
      previousQuoteValues.current = null;
      hasQuoteValueBaseline.current = false;
      if (quoteHighlightTimeout.current != null) {
        window.clearTimeout(quoteHighlightTimeout.current);
        quoteHighlightTimeout.current = null;
      }
      setUpdatedCells((current) => current.size === 0 ? current : new Set());
      return;
    }

    const quoteItems = liveQuotes.data?.items;
    if (!quoteItems || !liveQuotes.isFetchedAfterMount) return;

    const previous = previousQuoteValues.current;
    const next = new Map<string, number | null>();
    const changed = new Set<string>();
    const latestByTicker = new Map<string, (typeof quoteItems)[number]>();
    for (const event of quoteItems) latestByTicker.set(event.ticker, event);
    for (const event of latestByTicker.values()) {
      const fields = [
        ["price", event.price],
        ["change", event.change_pct],
        ["volume", event.volume],
      ] as const;
      for (const [field, rawValue] of fields) {
        const value = rawValue == null ? null : Number(rawValue);
        if (value != null && !Number.isFinite(value)) continue;
        const key = `${event.ticker}:${field}`;
        if (previous?.has(key) && previous.get(key) !== value) changed.add(key);
        next.set(key, value);
      }
    }

    if (!hasQuoteValueBaseline.current) {
      previousQuoteValues.current = next;
      hasQuoteValueBaseline.current = true;
      return;
    }

    previousQuoteValues.current = next;
    if (changed.size === 0) {
      if (quoteHighlightTimeout.current != null) {
        window.clearTimeout(quoteHighlightTimeout.current);
        quoteHighlightTimeout.current = null;
      }
      setUpdatedCells((current) => current.size === 0 ? current : new Set());
      return;
    }

    if (quoteHighlightTimeout.current != null) window.clearTimeout(quoteHighlightTimeout.current);
    setUpdatedCells(changed);
    quoteHighlightTimeout.current = window.setTimeout(() => {
      setUpdatedCells(new Set());
      quoteHighlightTimeout.current = null;
    }, 650);
  }, [liveQuotes.data, liveQuotes.isFetchedAfterMount, quoteSessionId]);
  useEffect(() => () => {
    if (quoteHighlightTimeout.current != null) window.clearTimeout(quoteHighlightTimeout.current);
  }, []);
  const liveByTicker = useMemo(
    () =>
      new Map(
        [...(liveQuotes.data?.items ?? [])].map(
          (event) => [event.ticker, event],
        ),
      ),
    [liveQuotes.data],
  );
  const hasCapturedTrades = (liveQuotes.data?.items ?? []).some(
    (event) => /signalr|stream|ssi_v3_trade/i.test(event.channel ?? ""),
  );

  const matchingItems = useMemo<MarketItem[]>(
    () =>
      [...(live.data?.items ?? [])]
        .sort(
          (a, b) => {
            const rank = (ticker: string) => {
              const index = POPULAR_SYMBOLS.indexOf(ticker as (typeof POPULAR_SYMBOLS)[number]);
              return index < 0 ? Number.MAX_SAFE_INTEGER : index;
            };
            return rank(a.ticker) - rank(b.ticker);
          },
        )
        .map((item): MarketItem => {
          const live = liveByTicker.get(item.ticker);
          const livePrice = Number(live?.price);
          const liveVolume = Number(live?.volume);
          const rawLiveChange = live?.change_pct;
          const liveChange = Number(rawLiveChange);
          const hasLiveQuote = live?.price != null && Number.isFinite(livePrice) && livePrice > 0;
          const hasLiveVolume = live?.volume != null && Number.isFinite(liveVolume) && liveVolume >= 0;
          const hasLiveChange = rawLiveChange != null && Number.isFinite(liveChange);
          return {
            ...item,
            company_name: POPULAR_COMPANY_NAMES[item.ticker] ?? item.company_name,
            sector: POPULAR_SECTORS[item.ticker] ?? item.sector,
            price: hasLiveQuote ? livePrice : Number.NaN,
            volume: hasLiveVolume ? liveVolume : Number.NaN,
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
  const items = matchingItems.slice(0, DISPLAY_LIMIT);
  const matchedCount = matchingItems.length;

  const totalVolume = items.reduce((sum, item) => sum + Number(item.volume || 0), 0);
  const volumeCount = items.filter((item) => Number.isFinite(item.volume)).length;
  const volumeSummary = volumeCount === 0
    ? "—"
    : volumeCount < items.length
      ? `Thiếu dữ liệu (${volumeCount}/${items.length} mã)`
      : money.format(totalVolume);
  const breadth = useMemo(() => {
    return items.reduce(
      (summary, item) => {
        const change = Number(item.change_pct);
        if (!Number.isFinite(change)) summary.unknown += 1;
        else if (change === 0) summary.ref += 1;
        else if (change > 0) summary.up += 1;
        else summary.down += 1;
        return summary;
      },
      { up: 0, down: 0, ref: 0, unknown: 0 },
    );
  }, [items]);
  const asOfDate = liveQuotes.data?.as_of ? new Date(liveQuotes.data.as_of) : null;
  const updatedAt = asOfDate && Number.isFinite(asOfDate.getTime())
    ? asOfDate.toLocaleString("vi-VN", {
        dateStyle: "short",
        timeStyle: "medium",
        timeZone: "Asia/Ho_Chi_Minh",
      })
    : null;
  const quoteStatus = hasCapturedTrades
    ? "Có sự kiện giao dịch từ stream SSI"
    : liveQuotes.isSuccess
      ? "SSI REST · trang làm mới định kỳ 5 giây"
      : liveQuotes.isFetching
        ? "Đang chờ phản hồi SSI"
        : "Chưa có phản hồi báo giá";

  return (
    <main className="page-shell dashboard-page concept-page concept-market-page">
      <header className="concept-page-heading">
        <div>
          <p className="concept-eyebrow">Dữ liệu SSI FCData</p>
          <h1>Thị trường</h1>
          <p className="concept-page-subtitle">Bảng giá SSI, với nguồn và thời điểm dữ liệu được ghi nhận rõ ràng.</p>
        </div>
        <div className="concept-source-state" aria-live="polite">
          <span className={`concept-state-mark ${session.isError || live.isError || liveQuotes.isError ? "is-warning" : ""}`} />
          <span>{liveQuotes.isError || live.isError || session.isError ? "SSI chưa sẵn sàng" : liveQuotes.isSuccess ? "Đã nhận phản hồi SSI" : "Đang chờ dữ liệu SSI"}</span>
        </div>
      </header>

      <section className="concept-market-summary" aria-label="Tình trạng bảng giá">
        <div><span>Mã SSI trả về</span><strong>{live.data?.items.length ?? "—"}</strong></div>
        <div><span>Kết quả khớp</span><strong>{live.isSuccess ? matchedCount : "—"}</strong></div>
        <div><span>Khối lượng · hàng hiển thị</span><strong>{volumeSummary}</strong></div>
        <div>
          <span>Độ rộng · hàng hiển thị</span>
          <strong className="concept-market-breadth">
            <i className="is-up">{breadth.up} tăng</i><i className="is-flat">{breadth.ref} tham chiếu</i><i className="is-down">{breadth.down} giảm</i>{breadth.unknown > 0 && <i>{breadth.unknown} thiếu</i>}
          </strong>
        </div>
      </section>

      <section className="concept-market-controls" aria-label="Bộ lọc bảng giá">
        <div>
          <h2><TrendingUp size={17} /> Bảng giá SSI</h2>
          <p>Dữ liệu chưa được SSI cung cấp hiển thị bằng dấu —.</p>
        </div>
        <div className="concept-market-capture">
          <strong><Clock3 size={14} /> {updatedAt ? hasCapturedTrades ? "SSI ghi nhận lúc" : "Thời điểm truy vấn SSI" : "Chưa có thời điểm ghi nhận"}</strong>
          <span>{updatedAt ?? "—"}</span>
          <small>{quoteStatus}</small>
        </div>
      </section>

      <section className="toolbar-section">
        <div className="sector-tabs">
          {SECTORS.map((sector) => (
            <button
              key={sector}
              type="button"
              className={`sector-tab-btn ${selectedSector === sector ? "active" : ""}`}
              onClick={() => setSelectedSector(sector)}
              aria-pressed={selectedSector === sector}
            >
              {sector}
            </button>
          ))}
        </div>

        <div className="toolbar">
          <div className="search-field-modern concept-market-search">
            <Search />
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              aria-label="Tìm theo mã hoặc tên doanh nghiệp"
              placeholder="Tìm mã hoặc tên doanh nghiệp"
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
          <span className="concept-market-result-count">
            Hiển thị <strong>{live.isSuccess ? items.length : "—"}</strong> / {live.isSuccess ? matchedCount : "—"} kết quả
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

      <section className="table-wrap concept-market-table-scroll" role="region" aria-label="Bảng giá SSI, có thể cuộn ngang" tabIndex={0}>
        <table className="concept-market-table">
          <thead>
            <tr>
              <th>Mã CK</th>
              <th>Doanh nghiệp</th>
              <th>Ngành</th>
              <th className="number">Giá SSI</th>
              <th className="number">Biến động</th>
              <th className="number">Khối lượng</th>
              <th aria-label="Hồ sơ mã"></th>
            </tr>
          </thead>
          <tbody>
            {items.length === 0 ? (
              <tr>
                <td colSpan={7} className="concept-market-empty">
                  {session.isLoading || live.isLoading ? <p className="concept-market-loading-message">Đang tải danh sách mã từ SSI…</p> : session.isError || live.isError ? <p>Chưa tải được danh sách mã SSI.</p> : <p>Không tìm thấy mã phù hợp với bộ lọc.</p>}
                </td>
              </tr>
            ) : (
              items.map((item) => {
                const change = Number(item.change_pct);
                const isPositive = change > 0;
                const isNegative = change < 0;
                const hasChange = Number.isFinite(change);
                const pillClass = !hasChange
                  ? "empty"
                  : isPositive
                  ? "up"
                  : isNegative
                  ? "down"
                  : "ref";

                return (
                  <tr key={item.ticker}>
                    <td>
                      <div className="ticker-cell concept-ticker-cell">
                        <Link className="ticker-link" to={`/asset/${item.ticker}`}>
                          {item.ticker}
                        </Link>
                        <span className="exchange-badge">{item.exchange}</span>
                      </div>
                    </td>
                    <td>
                      <strong className="concept-company-name">
                        {item.company_name}
                      </strong>
                    </td>
                    <td>
                      <span className="concept-sector-label">
                        {item.sector}
                      </span>
                    </td>
                    <td className="number">
                      <strong className={`concept-market-price ${updatedCells.has(`${item.ticker}:price`) ? "is-value-updated" : ""}`}>
                        {Number.isFinite(Number(item.price)) ? `${money.format(Number(item.price))} đ` : "—"}
                      </strong>
                    </td>
                    <td className="number">
                      <span className={`price-pill ${pillClass} ${updatedCells.has(`${item.ticker}:change`) ? "is-value-updated" : ""}`}>
                        {isPositive && <ArrowUpRight size={13} />}
                        {isNegative && <ArrowDownRight size={13} />}
                        {Number.isFinite(change) ? `${isPositive ? "+" : ""}${change.toFixed(2)}%` : "—"}
                      </span>
                    </td>
                    <td className="number">
                      <span className={`concept-market-volume ${updatedCells.has(`${item.ticker}:volume`) ? "is-value-updated" : ""}`}>
                        {Number.isFinite(Number(item.volume)) ? money.format(Number(item.volume)) : "—"}
                      </span>
                    </td>
                    <td>
                      <Link
                        to={`/asset/${item.ticker}`}
                        className="concept-market-detail"
                      >
                        <span>Hồ sơ</span>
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
      {matchedCount > DISPLAY_LIMIT && <p className="concept-market-limit">Đang hiển thị {DISPLAY_LIMIT} kết quả đầu. Thu hẹp bộ lọc để tìm thêm mã trong danh sách SSI.</p>}
    </main>
  );
}
