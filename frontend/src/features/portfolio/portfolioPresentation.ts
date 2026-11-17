import type { Holding, PortfolioSnapshot, PortfolioValue } from "../../types/api";

const unitPriceFormatter = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 6 });

export function numericValue(value: PortfolioValue | undefined): number | null {
  if (value == null || value === "") return null;
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function unitPricePresentation(value: PortfolioValue | undefined) {
  const amount = numericValue(value);
  return {
    display: amount == null ? "SSI chưa cung cấp" : unitPriceFormatter.format(amount),
    raw: value == null ? undefined : String(value),
  };
}

export function portfolioCoverage(snapshot: PortfolioSnapshot) {
  const holdings = snapshot.holdings ?? [];
  const zeroQuantity = (holding: Holding) => numericValue(holding.quantity) === 0;
  const quoted = holdings.filter((holding) =>
    numericValue(holding.quantity) != null && numericValue(holding.market_price) != null,
  ).length;
  const valuationReady = holdings.filter((holding) => zeroQuantity(holding)
    || (numericValue(holding.quantity) != null && numericValue(holding.market_price) != null)).length;
  const costed = holdings.filter((holding) =>
    numericValue(holding.quantity) != null
      && numericValue(holding.average_cost) != null
      && numericValue(holding.market_price) != null,
  ).length;
  const pnlReady = holdings.filter((holding) => zeroQuantity(holding)
    || (numericValue(holding.quantity) != null
      && numericValue(holding.average_cost) != null
      && numericValue(holding.market_price) != null)).length;
  const pnlRows = holdings.filter((holding) => numericValue(holding.unrealized_pnl) != null).length;
  return {
    total: holdings.length,
    quoted,
    valuationReady,
    zeroQuantity: holdings.filter(zeroQuantity).length,
    costed,
    pnlReady,
    pnlRows,
  };
}

export function portfolioSummary(snapshot: PortfolioSnapshot) {
  const coverage = portfolioCoverage(snapshot);
  const hasCalculatedPnl = snapshot.pnl_complete === true
    || (snapshot.pnl_complete == null && coverage.total > 0
      && (coverage.pnlRows === coverage.total
        || (coverage.pnlReady === coverage.total && numericValue(snapshot.unrealized_pnl) != null)));
  const hasCompleteValuation = snapshot.valuation_complete === true
    || (snapshot.valuation_complete == null && coverage.total > 0 && coverage.valuationReady === coverage.total);
  const reportedEquity = numericValue(snapshot.total_equity);
  const calculatedEquity = numericValue(snapshot.calculated_net_value);
  const usesReportedEquity = reportedEquity != null
    || snapshot.total_value_source === "ssi-ppmmr-total-equity"
    || snapshot.total_value_source === "ssi-account-balance-total-equity"
    || snapshot.total_value_source === "provider-total-equity";
  const usesCalculatedEquity = snapshot.total_value_source === "calculated-net-value"
    || calculatedEquity != null;
  return {
    coverage,
    equity: {
      value: reportedEquity != null
        ? snapshot.total_equity
        : usesReportedEquity
          ? snapshot.total_value
          : usesCalculatedEquity
            ? calculatedEquity != null ? snapshot.calculated_net_value ?? null : snapshot.total_value
            : null,
      source: usesReportedEquity ? "ssi" as const : usesCalculatedEquity ? "calculated" as const : "missing" as const,
    },
    cash: snapshot.cash,
    purchasingPower: snapshot.purchasing_power ?? snapshot.ppmmr?.purchasingPower ?? null,
    unrealizedPnl: hasCalculatedPnl ? snapshot.unrealized_pnl : null,
    pnlComplete: hasCalculatedPnl,
    marketValue: hasCompleteValuation ? snapshot.market_value : null,
    valuationComplete: hasCompleteValuation,
  };
}

export function quoteSourceLabel(holding: Holding): string {
  const source = holding.price_source?.toLowerCase();
  if (source === "sample" || source === "synthetic-example") return "Giá giả lập của danh mục mẫu";
  if (source === "ssi-v3-trade") return "Giá giao dịch SSI";
  if (source === "ssi-securities-summary") return "Giá thống kê ngày SSI";
  if (holding.price_source) return `Nguồn SSI: ${holding.price_source}`;
  return "Chưa rõ nguồn giá";
}

export function quoteDateLabel(holding: Holding): string | null {
  const labels: string[] = [];
  if (holding.price_trading_date) labels.push(`Phiên ${holding.price_trading_date}`);
  const asOf = holding.price_as_of ? new Date(holding.price_as_of) : null;
  if (asOf && !Number.isNaN(asOf.getTime())) labels.push(`giá tại ${asOf.toLocaleString("vi-VN")}`);
  const observedAt = holding.price_observed_at ? new Date(holding.price_observed_at) : null;
  if (observedAt && !Number.isNaN(observedAt.getTime())) labels.push(`thu thập lúc ${observedAt.toLocaleString("vi-VN")}`);
  return labels.length > 0 ? labels.join(" · ") : null;
}

export function accountQueryKey(sessionId: string, accountNo: string) {
  return ["portfolio-ssi-live", sessionId.trim(), accountNo.trim()] as const;
}
