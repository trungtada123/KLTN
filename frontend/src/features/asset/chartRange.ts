export type ChartRange = "1M" | "3M" | "1Y" | "ALL";

export const CHART_RANGES: Array<{ key: ChartRange; label: string; days?: number }> = [
  { key: "1M", label: "1M", days: 31 },
  { key: "3M", label: "3M", days: 93 },
  { key: "1Y", label: "1Y", days: 366 },
  { key: "ALL", label: "Tất cả" },
];

export function selectedChartRange(value: string | null): ChartRange {
  return CHART_RANGES.find(({ key }) => key === value?.toUpperCase())?.key ?? "1Y";
}

export function rangeBars<T extends { timestamp: string }>(bars: T[], range: ChartRange): T[] {
  const selected = CHART_RANGES.find(({ key }) => key === range);
  const last = bars.at(-1);
  if (!selected?.days || !last) return bars;
  const cutoff = Date.parse(last.timestamp) - selected.days * 24 * 60 * 60 * 1000;
  return bars.filter((bar) => Date.parse(bar.timestamp) >= cutoff);
}
