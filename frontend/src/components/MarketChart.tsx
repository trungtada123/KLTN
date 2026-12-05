import { useEffect, useRef } from "react";
import * as echarts from "echarts";

import type { MarketBar } from "../types/api";

const SMA_LINES = [
  {period: 20, color: "#2680c2"}, {period: 50, color: "#b17316"}, {period: 200, color: "#884bc2"},
];

function validCandles(bars: MarketBar[]) {
  return bars
    .filter((bar) => [bar.open, bar.high, bar.low, bar.close].every((v) => Number.isFinite(v) && v > 0)
      && Number.isFinite(bar.volume) && bar.volume >= 0)
    .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));
}

export function MarketChart({ bars, smaHistory }: { bars: MarketBar[]; smaHistory?: MarketBar[] }) {
  const element = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!element.current) return;
    const validBars = validCandles(bars);
    if (!validBars.length) return;
    const chart = echarts.init(element.current);
    const palette = () => {
      const style = getComputedStyle(document.documentElement);
      const color = (token: string) => style.getPropertyValue(token).trim();
      return { muted: color("--text-muted"), border: color("--border-subtle"), up: color("--price-up"), down: color("--price-down"), surface: color("--bg-surface"), text: color("--text-main") };
    };
    const colors = palette();
    const fullHistory = smaHistory ? validCandles(smaHistory) : [];
    const averages = SMA_LINES.filter(({period}) => fullHistory.length >= period).map(({period, color}) => {
      let sum = 0;
      const byDay = new Map<string, number>();
      fullHistory.forEach((bar, i) => {
        sum += bar.close;
        const expired = fullHistory[i - period];
        if (expired) sum -= expired.close;
        if (i + 1 >= period) byDay.set(bar.timestamp, sum / period);
      });
      return { name: `SMA ${period}`, color, values: validBars.map((bar) => byDay.get(bar.timestamp) ?? null) };
    }).filter((series) => series.values.some((value) => value !== null));
    chart.setOption({
      animation: false,
      ...(averages.length ? {legend: {
        data: averages.map((series) => series.name), top: 1, textStyle: {color: colors.text},
      }} : {}),
      dataZoom: [{ type: "inside", xAxisIndex: [0, 1], start: Math.max(0, 100 - Math.min(100, (260 / validBars.length) * 100)), end: 100 }, { type: "slider", xAxisIndex: [0, 1], bottom: 8, height: 22 }],
      grid: [{ left: 54, right: 18, top: averages.length ? 38 : 20, bottom: "35%" }, { left: 54, right: 18, top: "75%", height: "15%" }],
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross", crossStyle: { color: "#9db1bd" } },
        backgroundColor: colors.surface,
        borderColor: colors.border,
        borderWidth: 1,
        textStyle: { color: colors.text, fontSize: 12 },
        formatter: (params: unknown) => {
          const point = (Array.isArray(params) ? params[0] : params) as { dataIndex?: number };
          const index = point?.dataIndex ?? 0;
          const bar = validBars[index];
          if (!bar) return "";
          const date = new Date(bar.timestamp).toLocaleDateString("vi-VN", {
            day: "2-digit", month: "2-digit", year: "numeric", timeZone: "Asia/Ho_Chi_Minh",
          });
          const number = (value: number) => value.toLocaleString("vi-VN", { maximumFractionDigits: 2 });
          return [
            `<strong>${date}</strong>`,
            `Mở cửa: <b>${number(bar.open)}</b>`,
            `Cao nhất: <b>${number(bar.high)}</b>`,
            `Thấp nhất: <b>${number(bar.low)}</b>`,
            `Đóng cửa: <b>${number(bar.close)}</b>`,
            `Khối lượng: <b>${number(bar.volume)}</b>`,
            ...averages.flatMap((series) => {
              const value = series.values[index];
              return value == null ? [] : [`${series.name}: <b>${number(value)}</b>`];
            }),
          ].join("<br />");
        },
      },
      xAxis: [
        {
          type: "category",
          data: validBars.map((bar) => bar.timestamp.slice(0, 10)),
          boundaryGap: true,
          axisLabel: { color: colors.muted, hideOverlap: true, fontSize: 11 },
          axisLine: { lineStyle: { color: colors.border } },
        },
        {
          type: "category",
          gridIndex: 1,
          data: validBars.map((bar) => bar.timestamp.slice(0, 10)),
          show: false,
        },
      ],
      yAxis: [
        {
          scale: true,
          axisLabel: {
            color: colors.muted,
            formatter: (val: number) => val.toLocaleString("vi-VN"),
            fontSize: 11,
          },
          axisLine: { show: false },
          splitLine: { lineStyle: { color: colors.border, type: "dashed" } },
        },
        {
          gridIndex: 1,
          axisLabel: { color: colors.muted, fontSize: 10 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          type: "candlestick",
          data: validBars.map((bar) => [bar.open, bar.close, bar.low, bar.high]),
          itemStyle: {
            color: colors.up,
            color0: colors.down,
            borderColor: colors.up,
            borderColor0: colors.down,
          },
        },
        {
          type: "bar",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: validBars.map((bar) => ({
            value: bar.volume,
            itemStyle: {
              color: bar.close >= bar.open ? colors.up : colors.down,
              opacity: 0.45,
            },
          })),
        },
        ...averages.map((series) => ({
          name: series.name, type: "line" as const, data: series.values,
          showSymbol: false, connectNulls: false, lineStyle: { width: 1.5, color: series.color },
          itemStyle: { color: series.color },
        })),
      ],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    // Sidebar and evidence drawers change the container without a window resize.
    const observer = new ResizeObserver(resize);
    observer.observe(element.current);
    const themeObserver = new MutationObserver(() => {
      const next = palette();
      chart.setOption({
        tooltip: { backgroundColor: next.surface, borderColor: next.border, textStyle: { color: next.text } },
        legend: { textStyle: { color: next.text } },
        xAxis: [{ axisLabel: { color: next.muted }, axisLine: { lineStyle: { color: next.border } } }, {}],
        yAxis: [{ axisLabel: { color: next.muted }, splitLine: { lineStyle: { color: next.border } } }, { axisLabel: { color: next.muted } }],
        series: [
          { itemStyle: { color: next.up, color0: next.down, borderColor: next.up, borderColor0: next.down } },
          { data: validBars.map(bar => ({ value: bar.volume, itemStyle: { color: bar.close >= bar.open ? next.up : next.down, opacity: .45 } })) },
        ],
      });
    });
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => { observer.disconnect(); themeObserver.disconnect(); window.removeEventListener("resize", resize); chart.dispose(); };
  }, [bars, smaHistory]);
  return <div className="market-chart" ref={element} role="img" aria-label="Biểu đồ giá nến và khối lượng giao dịch" />;
}
