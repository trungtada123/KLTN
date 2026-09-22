import { useQuery, useQueries } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useParams } from "react-router";
import {
  ArrowLeft,
  TrendingUp,
  TrendingDown,
  BarChart2,
  Activity,
  DollarSign,
  PieChart,
  AlertCircle
} from "lucide-react";

import { marketApi } from "../../api/marketApi";
import { MarketChart } from "../../components/MarketChart";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });

type ChartRange = "1M" | "3M" | "1Y" | "ALL";
const CHART_RANGES: Array<{ key: ChartRange; label: string; days?: number }> = [
  { key: "1M", label: "1M", days: 31 },
  { key: "3M", label: "3M", days: 93 },
  { key: "1Y", label: "1Y", days: 366 },
  { key: "ALL", label: "Tất cả" },
];

function rangeBars<T extends { timestamp: string }>(bars: T[], range: ChartRange): T[] {
  const selected = CHART_RANGES.find((item) => item.key === range);
  if (!selected?.days || bars.length === 0) return bars;
  const last = bars.at(-1);
  if (!last) return bars;
  const latest = Date.parse(last.timestamp);
  const cutoff = latest - selected.days * 24 * 60 * 60 * 1000;
  return bars.filter((bar) => Date.parse(bar.timestamp) >= cutoff);
}

export function AssetPage() {
  const { ticker = "FPT" } = useParams();
  const [chartRange, setChartRange] = useState<ChartRange>("1Y");
  const session = useQuery({
    queryKey: ["ssi-fcdata-session"],
    queryFn: marketApi.startFcdataSession,
    staleTime: 8 * 60_000,
    retry: 1,
  });
  const live = useQuery({
    queryKey: ["ssi-asset", ticker, session.data?.session_id],
    queryFn: () => marketApi.ssiAsset(ticker, session.data!.session_id),
    enabled: Boolean(session.data?.session_id),
    retry: 1,
  });
  const [detail, history] = useQueries({
    queries: [
      { queryKey: ["asset", ticker], queryFn: () => marketApi.detail(ticker) },
      { queryKey: ["asset-history", ticker], queryFn: () => marketApi.history(ticker) },
    ],
  });

  // Live FCData is the source of truth for this page. Keep the loading state
  // visible until it settles instead of falling through to the legacy fixture
  // query while the SSI request is still in flight.
  if (session.isLoading || live.isLoading) {
    return (
      <main className="page-shell asset-page">
        <section className="state-panel state-loading" aria-live="polite">
          <div className="state-mark"><Activity size={22} /></div>
          <div>
            <p className="state-label">SSI FCData / đang đọc</p>
            <h2>Đang dựng hồ sơ {ticker}</h2>
            <p className="muted">Astro Fi đang chờ phiên dữ liệu thời gian thực trước khi vẽ biểu đồ.</p>
          </div>
        </section>
      </main>
    );
  }

  if (live.isSuccess) {
    const bars = live.data.history
      .map((row) => {
        const parsed = [row.open, row.high, row.low, row.close, row.volume]
          .map((value) => value == null || value === "" ? NaN : Number(value)) as number[];
        const [open = NaN, high = NaN, low = NaN, close = NaN, volume = NaN] = parsed;
        const date = new Date(`${row.trading_date.replaceAll("/", "-")}T00:00:00Z`);
        if (![open, high, low, close, volume].every(Number.isFinite) ||
            [open, high, low, close].some((value) => value <= 0) || volume < 0 || Number.isNaN(date.getTime())) return null;
        return { ticker: live.data.ticker, timestamp: date.toISOString(), open, high, low, close, volume, available_at: live.data.as_of };
      })
      .filter((bar): bar is NonNullable<typeof bar> => bar !== null)
      .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));
    const latest = live.data.latest ?? bars[bars.length - 1];
    const visibleBars = rangeBars(bars, chartRange);
    const technicals = live.data.technicals;

    return (
      <main className="page-shell asset-page">
        <div style={{ marginBottom: 16 }}>
          <Link
            to="/market"
            className="secondary-button"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              padding: "6px 12px",
              borderRadius: "8px",
              fontSize: "0.8rem",
            }}
          >
            <ArrowLeft size={14} /> Quay lại Thị trường
          </Link>
        </div>

        <div className="page-heading">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 4 }}>
              <span className="exchange-badge" style={{ fontSize: "0.75rem", padding: "3px 8px" }}>
                SSI FCData
              </span>
              <span className="status-pill">
                <span className="status-dot" /> Dữ liệu trực tuyến
              </span>
            </div>
            <h1>{live.data.ticker}</h1>
            <p className="muted">
              Lịch sử phiên giao dịch khớp lệnh từ SSI. {visibleBars.length} phiên đang hiển thị
            </p>
          </div>
          <div className="quote-display">
            <strong>{latest ? money.format(latest.close) : "—"} đ</strong>
            <span className="muted" style={{ fontSize: "0.82rem" }}>
              Cập nhật {live.data.as_of.slice(0, 16).replace("T", " ")} UTC
            </span>
          </div>
        </div>

        {/* Khung bọc biểu đồ - BẢO TOÀN NGUYÊN VẸN MARKETCHART THEO YÊU CẦU */}
        <section className="panel chart-panel">
          <div className="panel-heading">
            <h2>
              <BarChart2 size={18} color="var(--brand)" /> Giá và thanh khoản
            </h2>
            <div className="chart-range-controls" role="group" aria-label="Khoảng thời gian biểu đồ">
              {CHART_RANGES.map((range) => (
                <button
                  key={range.key}
                  type="button"
                  className={chartRange === range.key ? "active" : ""}
                  onClick={() => setChartRange(range.key)}
                  aria-pressed={chartRange === range.key}
                >
                  {range.label}
                </button>
              ))}
            </div>
          </div>
          {visibleBars.length > 1 ? (
            <MarketChart bars={visibleBars} />
          ) : (
            <p className="muted" style={{ padding: "40px 0", textAlign: "center" }}>
              SSI chưa trả đủ dữ liệu để vẽ biểu đồ cho mã này.
            </p>
          )}
        </section>

        <div className="panel-heading" style={{ border: 0, margin: "24px 0 10px", padding: 0 }}>
          <h2>
            <Activity size={18} color="var(--brand)" /> Chỉ báo kỹ thuật
          </h2>
        </div>
        <div className="metric-grid">
          {[
            ["SMA 20", technicals.sma20],
            ["SMA 50", technicals.sma50],
            ["SMA 200", technicals.sma200],
            ["RSI 14", technicals.rsi14],
            ["MACD", technicals.macd],
            ["Tín hiệu MACD", technicals.signal],
            [
              "Biến động 20 phiên",
              technicals.volatility20 != null ? `${(technicals.volatility20 * 100).toFixed(2)}%` : null,
            ],
            [
              "Return kỳ dữ liệu",
              technicals.return_period != null
                ? `${(technicals.return_period * 100).toFixed(2)}%`
                : null,
            ],
          ].map(([label, value]) => (
            <div className="metric" key={label}>
              <span>{label}</span>
              <strong>
                {value == null ? "—" : typeof value === "number" ? value.toFixed(2) : value}
              </strong>
            </div>
          ))}
        </div>

        <section className="panel" style={{ marginTop: 24 }}>
          <div className="panel-heading">
            <h2>
              <PieChart size={18} color="var(--brand)" /> Dữ liệu cơ bản
            </h2>
          </div>
          <p className="muted">{live.data.fundamentals_note || "Chưa có ghi chú bổ sung."}</p>
        </section>
      </main>
    );
  }

  if (session.isError || live.isError) {
    return (
      <main className="page-shell asset-page">
        <section className="state-panel state-error" role="alert">
          <div className="state-mark"><AlertCircle size={22} /></div>
          <div>
            <p className="state-label">SSI FCData / chưa có bằng chứng</p>
            <h2>Chưa thể đọc hồ sơ {ticker}</h2>
            <p className="muted">SSI chưa trả đủ dữ liệu trực tiếp nên Astro Fi không vẽ dữ liệu thay thế.</p>
            <button className="secondary-button" type="button" onClick={() => window.location.reload()}>
              Tải lại dữ liệu SSI <ArrowLeft size={14} style={{ transform: "rotate(180deg)" }} />
            </button>
          </div>
        </section>
      </main>
    );
  }

  if (detail.isLoading || history.isLoading) {
    return (
      <main className="page-shell">
        <p className="muted" style={{ padding: "40px 0" }}>
          Đang tải dữ liệu {ticker}...
        </p>
      </main>
    );
  }

  if (detail.isError || history.isError || !detail.data || !history.data) {
    return (
      <main className="page-shell">
        <div className="error-banner">Không tìm thấy mã {ticker} trong universe dữ liệu.</div>
        <Link to="/market" className="secondary-button" style={{ marginTop: 16 }}>
          Quay lại Bảng giá
        </Link>
      </main>
    );
  }

  const visibleHistory = useMemo(
    () => rangeBars(history.data.bars, chartRange),
    [history.data.bars, chartRange],
  );
  const technicals = detail.data.technicals;
  const fundamentals = detail.data.fundamentals;
  const changePct = Number(detail.data.change_pct);
  const isUp = changePct >= 0;

  return (
    <main className="page-shell asset-page">
      <div style={{ marginBottom: 16 }}>
        <Link
          to="/market"
          className="secondary-button"
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            padding: "6px 12px",
            borderRadius: "8px",
            fontSize: "0.8rem",
          }}
        >
          <ArrowLeft size={14} /> Quay lại Thị trường
        </Link>
      </div>

      <div className="page-heading">
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 4 }}>
            <span className="exchange-badge" style={{ fontSize: "0.75rem", padding: "3px 8px" }}>
              {detail.data.instrument.exchange}
            </span>
            <span
              style={{
                fontSize: "0.78rem",
                padding: "3px 8px",
                background: "#f1f5f9",
                borderRadius: "4px",
                color: "var(--ink-secondary)",
                fontWeight: 600,
              }}
            >
              {detail.data.instrument.sector}
            </span>
          </div>
          <h1>{detail.data.instrument.ticker}</h1>
          <p className="muted">
            {detail.data.instrument.company_name}. Nguồn: {detail.data.provider}
          </p>
        </div>
        <div className="quote-display">
          <strong>{money.format(detail.data.latest.close)} đ</strong>
          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <span className={`price-pill ${isUp ? "up" : "down"}`}>
              {isUp ? <TrendingUp size={13} /> : <TrendingDown size={13} />}
              {isUp ? "+" : ""}
              {changePct.toFixed(2)}%
            </span>
          </div>
        </div>
      </div>

      {/* Khung bọc biểu đồ - BẢO TOÀN NGUYÊN VẸN MARKETCHART THEO YÊU CẦU */}
      <section className="panel chart-panel">
        <div className="panel-heading">
          <h2>
            <BarChart2 size={18} color="var(--brand)" /> Giá và thanh khoản
          </h2>
          <span className="muted" style={{ fontSize: "0.8rem" }}>
            {visibleHistory.length} phiên, dữ liệu SSI FCData
          </span>
        </div>
        <div className="chart-range-controls" role="group" aria-label="Khoảng thời gian biểu đồ">
          {CHART_RANGES.map((range) => (
            <button
              key={range.key}
              type="button"
              className={chartRange === range.key ? "active" : ""}
              onClick={() => setChartRange(range.key)}
              aria-pressed={chartRange === range.key}
            >
              {range.label}
            </button>
          ))}
        </div>
        <MarketChart bars={visibleHistory} />
      </section>

      <div className="panel-heading" style={{ border: 0, margin: "24px 0 10px", padding: 0 }}>
        <h2>
          <Activity size={18} color="var(--brand)" /> Chỉ báo kỹ thuật
        </h2>
      </div>
      <div className="metric-grid">
        {[
          ["SMA 20", technicals.sma20],
          ["SMA 50", technicals.sma50],
          ["SMA 200", technicals.sma200],
          ["RSI 14", technicals.rsi14],
          ["MACD", technicals.macd],
          [
            "Biến động năm",
            technicals.volatility20 != null
              ? `${Number(technicals.volatility20).toFixed(2)}%`
              : null,
          ],
        ].map(([label, value]) => (
          <div className="metric" key={label}>
            <span>{label}</span>
            <strong>
              {value == null ? "—" : typeof value === "number" ? value.toFixed(2) : value}
            </strong>
          </div>
        ))}
      </div>

      <section className="panel" style={{ marginTop: 24 }}>
        <div className="panel-heading">
          <h2>
            <DollarSign size={18} color="var(--brand)" /> Dữ liệu cơ bản và định giá
          </h2>
          <span className="muted" style={{ fontSize: "0.8rem" }}>
            Kỳ báo cáo: {fundamentals.as_of.slice(0, 10)}
          </span>
        </div>
        <div className="fundamental-grid">
          <div className="fundamental-card">
            <span>Vốn hóa thị trường</span>
            <strong>{money.format(fundamentals.market_cap)} đ</strong>
          </div>
          <div className="fundamental-card">
            <span>P/E (Hệ số giá/thu nhập)</span>
            <strong>{Number(fundamentals.pe).toFixed(2)}x</strong>
          </div>
          <div className="fundamental-card">
            <span>P/B (Hệ số giá/sổ sách)</span>
            <strong>{Number(fundamentals.pb).toFixed(2)}x</strong>
          </div>
          <div className="fundamental-card">
            <span>EPS (Thu nhập/cổ phiếu)</span>
            <strong>{money.format(fundamentals.eps)} đ</strong>
          </div>
          <div className="fundamental-card">
            <span>ROE (Tỷ suất sinh lời vốn)</span>
            <strong>{Number(fundamentals.roe).toFixed(2)}%</strong>
          </div>
          <div className="fundamental-card">
            <span>Tỷ suất Cổ tức</span>
            <strong>{Number(fundamentals.dividend_yield).toFixed(2)}%</strong>
          </div>
        </div>
      </section>
    </main>
  );
}
