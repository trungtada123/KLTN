import { FormEvent, useEffect, useRef, useState } from "react";
import * as echarts from "echarts";

import { marketApi } from "../../api/marketApi";
import type { BacktestResult } from "../../types/api";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });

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
      series: [{ type: "line", smooth: true, showSymbol: false, data: points.map((point) => point.equity), lineStyle: { color: "#1d8068", width: 2 }, areaStyle: { color: "rgba(29,128,104,.12)" } }],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => { window.removeEventListener("resize", resize); chart.dispose(); };
  }, [points]);
  return <div className="market-chart" ref={element} aria-label="Equity curve" />;
}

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

  return <main className="page-shell backtest-page">
    <div className="page-heading"><div><p className="eyebrow">Point-in-time · market-only</p><h1>Backtest</h1><p className="muted">BKT-0 buy-and-hold, BKT-1 tái cân bằng hoặc BKT-2 chọn tín hiệu MA20/RSI14/volatility. Lệnh khớp ở open phiên kế tiếp.</p></div><span className="status-pill"><span className="status-dot" />Deterministic</span></div>
    <form className="panel backtest-form" onSubmit={submit}>
      <label>Chiến lược<select value={strategy} onChange={(event) => setStrategy(event.target.value as "BKT-0" | "BKT-1" | "BKT-2")}><option value="BKT-0">BKT-0 · Buy & hold equal-weight</option><option value="BKT-1">BKT-1 · Rebalance equal-weight</option><option value="BKT-2">BKT-2 · MA20 + RSI14 + volatility</option></select></label>
      <label>Vốn ban đầu<input inputMode="numeric" value={cash} onChange={(event) => setCash(event.target.value)} /></label>
      <button type="submit" disabled={pending}>{pending ? "Đang chạy..." : "Chạy backtest"}</button>
    </form>
    {error && <p className="error-banner">{error}</p>}
    {result && <>
      <div className="metric-grid summary-grid"><div className="metric"><span>Final equity</span><strong>{money.format(result.final_equity)} đ</strong></div><div className="metric"><span>Tổng lợi nhuận</span><strong className={result.total_return >= 0 ? "positive" : "negative"}>{(result.total_return * 100).toFixed(2)}%</strong></div><div className="metric"><span>Max drawdown</span><strong className="negative">{(result.max_drawdown * 100).toFixed(2)}%</strong></div><div className="metric"><span>Giao dịch</span><strong>{result.trades.length}</strong></div></div>
      {result.benchmark && <p className="muted">Benchmark BKT-0: {(result.benchmark.total_return * 100).toFixed(2)}% · Excess return: {(result.benchmark.excess_return * 100).toFixed(2)}%</p>}
      <section className="panel chart-panel"><div className="panel-heading"><h2>Equity curve</h2><span className="muted">{result.start_at.slice(0, 10)} → {result.end_at.slice(0, 10)}</span></div><EquityChart points={result.equity_curve} /></section>
      <section className="panel"><div className="panel-heading"><h2>Audit</h2><span className="muted">Config hash {result.config_hash.slice(0, 12)}…</span></div><div className="table-wrap compact"><table><thead><tr><th>Thời điểm</th><th>Mã</th><th>Side</th><th className="number">Qty</th><th className="number">Giá</th><th className="number">Phí + thuế</th></tr></thead><tbody>{result.trades.slice(0, 100).map((trade, index) => <tr key={`${trade.timestamp}-${trade.ticker}-${index}`}><td>{trade.timestamp.slice(0, 10)}</td><td className="ticker-link">{trade.ticker}</td><td className={trade.side === "buy" ? "positive" : "negative"}>{trade.side}</td><td className="number">{money.format(trade.quantity)}</td><td className="number">{money.format(trade.price)}</td><td className="number">{money.format(trade.fee + trade.tax)}</td></tr>)}</tbody></table></div></section>
      <p className="notice">Snapshot: {result.dataset_snapshot_id} · Kết quả có thể tái lập theo config hash.</p>
    </>}
  </main>;
}
