import { useEffect, useRef } from "react";
import * as echarts from "echarts";

import type { MarketBar } from "../types/api";

export function MarketChart({ bars }: { bars: MarketBar[] }) {
  const element = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!element.current) return;
    const chart = echarts.init(element.current);
    chart.setOption({
      animation: false,
      toolbox: { right: 8, top: 0, iconStyle: { borderColor: "#7b91a1" }, feature: { dataZoom: { yAxisIndex: "none", title: { zoom: "Phóng to", back: "Thu nhỏ" } }, restore: { title: "Đặt lại" }, saveAsImage: { title: "Tải ảnh" } } },
      dataZoom: [{ type: "inside", xAxisIndex: [0, 1], start: Math.max(0, 100 - (bars.length ? Math.min(100, (260 / bars.length) * 100) : 100)), end: 100 }, { type: "slider", xAxisIndex: [0, 1], bottom: 8, height: 22 }],
      grid: [{ left: 48, right: 18, top: 20, height: "57%" }, { left: 48, right: 18, top: "75%", height: "15%" }],
      tooltip: { trigger: "axis", axisPointer: { type: "cross", crossStyle: { color: "#9db1bd" } }, backgroundColor: "#102337", borderWidth: 0, textStyle: { color: "#f5fbfc" }, valueFormatter: (value: number) => value.toLocaleString("vi-VN") },
      xAxis: [{ type: "category", data: bars.map((bar) => bar.timestamp.slice(0, 10)), boundaryGap: true, axisLabel: { color: "#6d8293", hideOverlap: true }, axisLine: { lineStyle: { color: "#cbd9e3" } } }, { type: "category", gridIndex: 1, data: bars.map((bar) => bar.timestamp.slice(0, 10)), show: false }],
      yAxis: [{ scale: true, axisLabel: { color: "#6d8293" }, axisLine: { show: false }, splitLine: { lineStyle: { color: "#e6eef2" } } }, { gridIndex: 1, axisLabel: { color: "#93a5b2" }, splitLine: { show: false } }],
      series: [{ type: "candlestick", data: bars.map((bar) => [bar.open, bar.close, bar.low, bar.high]), itemStyle: { color: "#0c837b", color0: "#d35a59", borderColor: "#0c837b", borderColor0: "#d35a59" } }, { type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: bars.map((bar) => ({ value: bar.volume, itemStyle: { color: bar.close >= bar.open ? "#8acdc0" : "#efaaa5" } })) }],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => { window.removeEventListener("resize", resize); chart.dispose(); };
  }, [bars]);
  return <div className="market-chart" ref={element} aria-label="Candlestick and volume chart" />;
}
