import { useEffect, useRef } from "react";
import * as echarts from "echarts";

import type { MarketBar } from "../types/api";

export function MarketChart({ bars }: { bars: MarketBar[] }) {
  const element = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!element.current) return;
    const validBars = bars
      .filter((bar) => [bar.open, bar.high, bar.low, bar.close, bar.volume].every(Number.isFinite))
      .filter((bar) => [bar.open, bar.high, bar.low, bar.close].every((value) => value > 0) && bar.volume >= 0)
      .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));
    if (!validBars.length) return;
    const chart = echarts.init(element.current);
    chart.setOption({
      animation: false,
      dataZoom: [{ type: "inside", xAxisIndex: [0, 1], start: Math.max(0, 100 - Math.min(100, (260 / validBars.length) * 100)), end: 100 }, { type: "slider", xAxisIndex: [0, 1], bottom: 8, height: 22 }],
      grid: [{ left: 48, right: 18, top: 20, height: "57%" }, { left: 48, right: 18, top: "75%", height: "15%" }],
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross", crossStyle: { color: "#9db1bd" } },
        backgroundColor: "#102337",
        borderWidth: 0,
        textStyle: { color: "#f5fbfc", fontSize: 12 },
        formatter: (params: unknown) => {
          const point = (Array.isArray(params) ? params[0] : params) as { dataIndex?: number };
          const index = point?.dataIndex ?? 0;
          const bar = validBars[index];
          if (!bar) return "";
          const date = new Date(bar.timestamp).toLocaleDateString("vi-VN", {
            day: "2-digit", month: "2-digit", year: "numeric",
          });
          const number = (value: number) => value.toLocaleString("vi-VN", { maximumFractionDigits: 2 });
          return [
            `<strong style="color:#ffffff">${date}</strong>`,
            `Mở cửa: <b>${number(bar.open)}</b>`,
            `Cao nhất: <b>${number(bar.high)}</b>`,
            `Thấp nhất: <b>${number(bar.low)}</b>`,
            `Đóng cửa: <b>${number(bar.close)}</b>`,
            `Khối lượng: <b>${number(bar.volume)}</b>`,
          ].join("<br />");
        },
      },
      xAxis: [{ type: "category", data: validBars.map((bar) => bar.timestamp.slice(0, 10)), boundaryGap: true, axisLabel: { color: "#6d8293", hideOverlap: true }, axisLine: { lineStyle: { color: "#cbd9e3" } } }, { type: "category", gridIndex: 1, data: validBars.map((bar) => bar.timestamp.slice(0, 10)), show: false }],
      yAxis: [{ scale: true, axisLabel: { color: "#6d8293" }, axisLine: { show: false }, splitLine: { lineStyle: { color: "#e6eef2" } } }, { gridIndex: 1, axisLabel: { color: "#93a5b2" }, splitLine: { show: false } }],
      series: [{ type: "candlestick", data: validBars.map((bar) => [bar.open, bar.close, bar.low, bar.high]), itemStyle: { color: "#1a9c63", color0: "#d8453f", borderColor: "#1a9c63", borderColor0: "#d8453f" } }, { type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: validBars.map((bar) => ({ value: bar.volume, itemStyle: { color: bar.close >= bar.open ? "#8acda8" : "#efaaa5" } })) }],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => { window.removeEventListener("resize", resize); chart.dispose(); };
  }, [bars]);
  return <div className="market-chart" ref={element} aria-label="Candlestick and volume chart" />;
}
