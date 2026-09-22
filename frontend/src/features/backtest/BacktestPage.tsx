import { FormEvent, useEffect, useRef, useState } from "react";
import * as echarts from "echarts";
import {
  Play,
  TrendingUp,
  TrendingDown,
  Percent,
  AlertTriangle,
  CheckCircle2,
  Layers,
  Calendar,
  Activity,
  ArrowRight
} from "lucide-react";

import { marketApi } from "../../api/marketApi";
import type { BacktestResult } from "../../types/api";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });

// GIỮ NGUYÊN 100% LOGIC BIỂU ĐỒ THEO YÊU CẦU CỦA USER (ĐỪNG CHẠM TỚI PHẦN BIỂU ĐỒ)
function EquityChart({ points }: { points: BacktestResult["equity_curve"] }) {
  const element = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!element.current || points.length === 0) return;
    const chart = echarts.init(element.current);
    chart.setOption({
      animation: false,
      grid: { left: 58, right: 24, top: 22, bottom: 36 },
      tooltip: { trigger: "axis", valueFormatter: (value: number) => money.format(value) },
      xAxis: { type: "category", data: points.map((point) => point.timestamp.slice(0, 10)) },
      yAxis: { type: "value", axisLabel: { formatter: (value: number) => money.format(value) } },
      series: [
        {
          type: "line",
          smooth: true,
          showSymbol: false,
          data: points.map((point) => point.equity),
          lineStyle: { color: "#1d8068", width: 2 },
          areaStyle: { color: "rgba(29,128,104,.12)" },
        },
      ],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => {
      window.removeEventListener("resize", resize);
      chart.dispose();
    };
  }, [points]);
  return <div className="market-chart" ref={element} aria-label="Equity curve" />;
}

const CAPITAL_PRESETS = [
  { label: "50 triệu", value: "50000000" },
  { label: "100 triệu", value: "100000000" },
  { label: "500 triệu", value: "500000000" },
  { label: "1 tỷ", value: "1000000000" },
];

export function BacktestPage() {
  const [strategy, setStrategy] = useState<"BKT-0" | "BKT-1" | "BKT-2">("BKT-0");
  const [cash, setCash] = useState("100000000");
  const [result, setResult] = useState<BacktestResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      setResult(await marketApi.backtest({ strategy_id: strategy, initial_cash: Number(cash) }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể chạy backtest");
    } finally {
      setPending(false);
    }
  }

  const isProfit = result ? result.total_return >= 0 : false;

  return (
    <main className="page-shell backtest-page">
      <div className="page-heading">
        <div>
          <h1>Kiểm thử Chiến lược</h1>
          <p className="muted">
            Mô phỏng point-in-time không rò rỉ dữ liệu tương lai. Lệnh thực thi tại giá Open của phiên kế tiếp.
          </p>
        </div>
        <span className="status-pill">
          <span className="status-dot" /> Mô phỏng Tất định (Deterministic)
        </span>
      </div>

      <form className="panel backtest-form" onSubmit={submit}>
        <label>
          Chiến lược định lượng
          <select
            value={strategy}
            onChange={(event) =>
              setStrategy(event.target.value as "BKT-0" | "BKT-1" | "BKT-2")
            }
          >
            <option value="BKT-0">BKT-0 — Mua và nắm giữ tỷ trọng đều (Buy & Hold Equal-Weight)</option>
            <option value="BKT-1">BKT-1 — Tái cân bằng định kỳ tỷ trọng đều (Rebalance Equal-Weight)</option>
            <option value="BKT-2">BKT-2 — Tín hiệu kỹ thuật đa chỉ báo (MA20 + RSI14 + Volatility)</option>
          </select>
        </label>

        <label>
          Vốn đầu tư ban đầu (VND)
          <input
            inputMode="numeric"
            value={cash}
            onChange={(event) => setCash(event.target.value)}
          />
          <div className="capital-presets">
            {CAPITAL_PRESETS.map((preset) => (
              <button
                type="button"
                key={preset.value}
                className="preset-chip"
                onClick={() => setCash(preset.value)}
              >
                {preset.label}
              </button>
            ))}
          </div>
        </label>

        <button type="submit" disabled={pending} style={{ height: 42, alignSelf: "center" }}>
          {pending ? (
            "Đang tính toán..."
          ) : (
            <>
              <Play size={15} />
              <span>Chạy Backtest</span>
            </>
          )}
        </button>
      </form>

      {error && <div className="error-banner">{error}</div>}

      {result && (
        <>
          <div className="market-overview">
            <div className="overview-card overview-primary">
              <span>Giá trị tài sản cuối kỳ</span>
              <strong>{money.format(result.final_equity)} đ</strong>
              <em>Vốn ban đầu: {money.format(Number(cash))} đ</em>
            </div>

            <div className="overview-card">
              <span>Tổng tỷ suất lợi nhuận</span>
              <strong className={isProfit ? "positive" : "negative"}>
                {isProfit ? "+" : ""}
                {(result.total_return * 100).toFixed(2)}%
              </strong>
              <em>Trong suốt chu kỳ kiểm thử</em>
            </div>

            <div className="overview-card">
              <span>Mức sụt giảm tối đa</span>
              <strong className="negative">
                {(result.max_drawdown * 100).toFixed(2)}%
              </strong>
              <em>Max Drawdown rủi ro lớn nhất</em>
            </div>

            <div className="overview-card">
              <span>Tổng số lệnh khớp</span>
              <strong>{result.trades.length}</strong>
              <em>Lệnh mua & bán được thực thi</em>
            </div>
          </div>

          {result.benchmark && (
            <div className="notice" style={{ margin: "16px 0 24px" }}>
              <Activity size={16} />
              <span>
                <strong>Đối chiếu Benchmark BKT-0:</strong> Tỷ suất:{" "}
                <strong>{(result.benchmark.total_return * 100).toFixed(2)}%</strong>. Lợi nhuận vượt trội (Excess Return):{" "}
                <strong className={result.benchmark.excess_return >= 0 ? "positive" : "negative"}>
                  {(result.benchmark.excess_return * 100).toFixed(2)}%
                </strong>
              </span>
            </div>
          )}

          {/* Khung bọc biểu đồ - BẢO TOÀN NGUYÊN VẸN EQUITYCHART THEO YÊU CẦU */}
          <section className="panel chart-panel">
            <div className="panel-heading">
              <h2>
                <TrendingUp size={18} color="var(--brand)" /> Đường cong Tài sản (Equity Curve)
              </h2>
              <span className="muted" style={{ fontSize: "0.82rem" }}>
                Thời gian kiểm thử: {result.start_at.slice(0, 10)} → {result.end_at.slice(0, 10)}
              </span>
            </div>
            <EquityChart points={result.equity_curve} />
          </section>

          {/* Nhật ký lệnh giao dịch */}
          <section className="panel" style={{ marginTop: 24 }}>
            <div className="panel-heading">
              <h2>
                <Layers size={18} color="var(--brand)" /> Nhật ký Lệnh giao dịch (Audit Log)
              </h2>
              <span className="muted" style={{ fontSize: "0.82rem" }}>
                Config Hash: <code>{result.config_hash.slice(0, 12)}…</code>
              </span>
            </div>
            <div className="table-wrap compact">
              <table>
                <thead>
                  <tr>
                    <th>Thời điểm</th>
                    <th>Mã CK</th>
                    <th>Chiều lệnh</th>
                    <th className="number">Khối lượng</th>
                    <th className="number">Giá khớp</th>
                    <th className="number">Thuế + Phí</th>
                  </tr>
                </thead>
                <tbody>
                  {result.trades.slice(0, 100).map((trade, index) => {
                    const isBuy = trade.side === "buy";
                    return (
                      <tr key={`${trade.timestamp}-${trade.ticker}-${index}`}>
                        <td style={{ fontFamily: "var(--font-mono)", fontSize: "0.82rem" }}>
                          {trade.timestamp.slice(0, 10)}
                        </td>
                        <td>
                          <span className="ticker-link" style={{ fontSize: "0.82rem", padding: "2px 6px" }}>
                            {trade.ticker}
                          </span>
                        </td>
                        <td>
                          <span className={`price-pill ${isBuy ? "up" : "down"}`} style={{ fontSize: "0.74rem" }}>
                            {isBuy ? "MUA (BUY)" : "BÁN (SELL)"}
                          </span>
                        </td>
                        <td className="number">{money.format(trade.quantity)}</td>
                        <td className="number">{money.format(trade.price)} đ</td>
                        <td className="number" style={{ color: "var(--muted)" }}>
                          {money.format(trade.fee + trade.tax)} đ
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          <p className="notice" style={{ marginTop: 20 }}>
            <CheckCircle2 size={16} />
            <span>
              Snapshot ID: <code>{result.dataset_snapshot_id}</code>. Toàn bộ kết quả có thể kiểm chứng độc lập và tái lập 100% theo mã cấu hình.
            </span>
          </p>
        </>
      )}
    </main>
  );
}
