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
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { preferredMarketSnapshot } from "../market/snapshotSelection";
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
          lineStyle: { color: "#4f46e5", width: 2.2 },
          areaStyle: { color: "rgba(79, 70, 229, 0.12)" },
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
  const [params] = useSearchParams();
  const [strategy, setStrategy] = useState<"BKT-0" | "BKT-1" | "BKT-2">("BKT-0");
  const [cash, setCash] = useState("100000000");
  const [result, setResult] = useState<BacktestResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const snapshots = useQuery({queryKey:["market-snapshots"], queryFn:marketApi.snapshots});
  const [snapshotId, setSnapshotId] = useState(params.get("snapshot")||"");
  const [tickerInput,setTickerInput] = useState<string|null>(params.get("tickers"));
  const selectedId = snapshotId || preferredMarketSnapshot(snapshots.data?.snapshots)?.id || "";
  const selected = snapshots.data?.snapshots.find(s => s.id === selectedId);
  const pilot=["HPG","FPT","TCB","ACB","VCB"].filter(t=>selected?.tickers.includes(t));
  const defaultTickers=(pilot.length?pilot:selected?.tickers.slice(0,5)??[]).join(", ");
  const previewTicker=(tickerInput??defaultTickers).split(",").map(t=>t.trim().toUpperCase()).find(t=>selected?.tickers.includes(t));

  async function submit(event: FormEvent) {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      if (!selectedId) throw new Error("Chưa có snapshot để chạy backtest. Hãy hoàn tất ETL thị trường.");
      const tickers=(tickerInput??defaultTickers).split(",").map(t=>t.trim().toUpperCase()).filter(Boolean);
      if(!tickers.length||tickers.length>50) throw new Error("Chọn từ 1 đến 50 mã, ngăn cách bằng dấu phẩy.");
      setResult(await marketApi.backtest({ strategy_id: strategy, initial_cash: Number(cash), dataset_snapshot_id: selectedId,tickers }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể chạy backtest");
    } finally {
      setPending(false);
    }
  }

  const isProfit = result ? result.total_return >= 0 : false;
  const feeTotal = result?.trades.reduce((sum, trade) => sum + trade.fee, 0) ?? 0;
  const taxTotal = result?.trades.reduce((sum, trade) => sum + trade.tax, 0) ?? 0;

  return (
    <main className="page-shell backtest-page concept-page concept-backtest-page">
      <header className="concept-page-heading">
        <div>
          <p className="concept-eyebrow">Nghiên cứu định lượng</p>
          <h1>Kiểm thử chiến lược</h1>
          <p className="concept-page-subtitle">Mô phỏng hồi cứu trên snapshot lịch sử đã chọn; tín hiệu dùng các phiên trước, lệnh được tính tại giá mở cửa phiên kế tiếp.</p>
        </div>
        <span className="concept-evidence-status"><Activity size={15} /> Kết quả từ API backtest</span>
      </header>

      <form className="panel backtest-form concept-backtest-form" onSubmit={submit}>
        <label>Snapshot dữ liệu đầu vào
          <select aria-label="Snapshot dữ liệu đầu vào" value={selectedId} onChange={e=>{setSnapshotId(e.target.value);setTickerInput(null);setResult(null);}}>
            {!selectedId && <option value="">Chưa có snapshot — cần chạy ETL</option>}
            {snapshots.data?.snapshots.map(s=><option key={s.id} value={s.id}>{s.label} · {s.id}</option>)}
          </select>
          {snapshots.isError && <span role="alert">Không tải được danh sách snapshot. Hãy kiểm tra API/PostgreSQL.</span>}
          {selected && <span>{selected.data_kind === "fixture" ? "Dữ liệu mẫu — không phải giá SSI thật." : `${selected.tickers.length>10?`${selected.tickers.length} mã có lịch sử`:selected.tickers.join(", ")} · ${selected.row_count} dòng · ghi nhận ${new Date(selected.as_of).toLocaleString("vi-VN")}`}</span>}
          {selected && previewTicker && selected.data_kind !== "fixture" && <Link to={`/asset/${encodeURIComponent(previewTicker)}?snapshot=${encodeURIComponent(selectedId)}`}>Xem đúng lịch sử đầu vào trên biểu đồ</Link>}
        </label>
        <label>Mã dùng trong phép thử (1–50 mã)
          <input aria-label="Mã dùng trong backtest" value={tickerInput??defaultTickers} onChange={e=>{setTickerInput(e.target.value);setResult(null);}} placeholder="HPG, FPT, TCB, ACB, VCB"/>
          <span>Chọn rõ phạm vi; dữ liệu toàn thị trường không có nghĩa mọi mã đều có cùng lịch giao dịch.</span>
        </label>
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
            value={Number(cash.replace(/\D/g, "") || 0).toLocaleString("vi-VN")}
            onChange={(event) => {
              const raw = event.target.value.replace(/\D/g, "");
              setCash(raw || "0");
            }}
          />
          <div className="capital-presets">
            {CAPITAL_PRESETS.map((preset) => (
              <button
                type="button"
                key={preset.value}
                className={`preset-chip ${cash === preset.value ? "active" : ""}`}
                onClick={() => setCash(preset.value)}
              >
                {preset.label}
              </button>
            ))}
          </div>
        </label>

        <button type="submit" disabled={pending || !selectedId || snapshots.isError} className="concept-backtest-submit" aria-live="polite">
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

      {!result && !pending && !error && (
        <section className="concept-backtest-empty" aria-live="polite">
          <span className="concept-backtest-empty-mark"><Activity size={19} /></span>
          <div>
            <h2>Chưa có kết quả kiểm thử</h2>
            <p>Chọn chiến lược và vốn ban đầu, rồi chạy kiểm thử để xem kết quả từ API.</p>
          </div>
        </section>
      )}

      {result && (
        <>
          <p className="notice" role="status">{result.dataset_snapshot?.data_kind === "fixture" ? "Dữ liệu mẫu — không dùng để kết luận hiệu quả trên thị trường thật." : result.dataset_snapshot?.label} · Snapshot: {result.dataset_snapshot_id}</p>
            {result.dataset_snapshot?.replay_notice && <p className="notice">{result.dataset_snapshot.replay_notice}</p>}
            {!!result.dataset_snapshot?.rejected_count&&<p className="notice" role="alert">Snapshot có {result.dataset_snapshot.rejected_count} dòng nguồn bị cách ly. Kiểm tra coverage của các mã đã chọn trước khi kết luận.</p>}
          {result.calendar_alignment && <p>Chỉ dùng {result.calendar_alignment.common_sessions} phiên chung đúng timestamp; không ghép các phiên khác ngày.</p>}
          <dl className="concept-backtest-summary" aria-label="Kết quả kiểm thử">
            <div><dt>Vốn ban đầu</dt><dd>{money.format(result.initial_cash)} đ</dd></div>
            <div><dt>Giá trị cuối kỳ</dt><dd>{money.format(result.final_equity)} đ</dd></div>
            <div><dt>Tỷ suất lợi nhuận</dt><dd className={isProfit ? "positive" : "negative"}>{isProfit ? "+" : ""}{(result.total_return * 100).toFixed(2)}%</dd></div>
            <div><dt>Sụt giảm tối đa</dt><dd className="negative">{(result.max_drawdown * 100).toFixed(2)}%</dd></div>
            <div><dt>Lệnh đã khớp</dt><dd>{result.trades.length}</dd></div>
            <div><dt>Phí + thuế ghi nhận</dt><dd>{money.format(feeTotal + taxTotal)} đ</dd></div>
          </dl>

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
          <section className="panel chart-panel concept-backtest-chart">
            <div className="panel-heading">
              <h2>
                <TrendingUp size={18} color="var(--brand)" /> Đường cong Tài sản (Equity Curve)
              </h2>
              <span className="muted">
                Thời gian kiểm thử: {result.start_at.slice(0, 10)} → {result.end_at.slice(0, 10)}
              </span>
            </div>
            <EquityChart points={result.equity_curve} />
          </section>

          {/* Nhật ký lệnh giao dịch */}
          <section className="panel concept-backtest-trades">
            <div className="panel-heading">
              <h2>
                <Layers size={18} color="var(--brand)" /> Nhật ký Lệnh giao dịch (Audit Log)
              </h2>
              <span className="muted">
                Phí {money.format(feeTotal)} đ · Thuế {money.format(taxTotal)} đ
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
                        <td style={{ fontFamily: "var(--font-mono)" }}>
                          {trade.timestamp.slice(0, 10)}
                        </td>
                        <td>
                          <span className="ticker-link" style={{ padding: "3px 8px" }}>
                            {trade.ticker}
                          </span>
                        </td>
                        <td>
                          <span className={`price-pill ${isBuy ? "up" : "down"}`}>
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

          <p className="notice concept-backtest-snapshot">
            <CheckCircle2 size={16} />
            <span>
              Kết quả dùng snapshot dữ liệu và mã cấu hình được ghi dưới đây để đối chiếu.
            </span>
          </p>
          <details className="concept-run-identifiers">
            <summary>Thông tin cấu hình và snapshot</summary>
            <dl>
              <div><dt>Mã cấu hình</dt><dd><code>{result.config_hash}</code></dd></div>
              <div><dt>Snapshot dữ liệu</dt><dd><code>{result.dataset_snapshot_id}</code></dd></div>
              <div><dt>Chiến lược</dt><dd><code>{result.strategy_id}</code></dd></div>
              <div><dt>Cửa sổ kiểm thử</dt><dd>{result.start_at.slice(0, 10)} → {result.end_at.slice(0, 10)}</dd></div>
            </dl>
          </details>
        </>
      )}
    </main>
  );
}
