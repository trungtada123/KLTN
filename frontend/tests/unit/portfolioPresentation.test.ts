import { describe, expect, it } from "vitest";

import type { Holding, PortfolioSnapshot } from "../../src/types/api";
import {
  accountQueryKey,
  numericValue,
  portfolioCoverage,
  portfolioSummary,
  quoteDateLabel,
  quoteSourceLabel,
  unitPricePresentation,
} from "../../src/features/portfolio/portfolioPresentation";

const snapshot = (overrides: Partial<PortfolioSnapshot> = {}): PortfolioSnapshot => ({
  as_of: "2026-10-04T03:00:00.000Z",
  cash: null,
  market_value: null,
  total_value: null,
  realized_pnl: null,
  unrealized_pnl: null,
  hhi: null,
  holdings: [],
  ...overrides,
});

const holding = (overrides: Partial<Holding> = {}): Holding => ({
  ticker: "FPT",
  quantity: "10",
  average_cost: null,
  market_price: "0",
  market_value: null,
  unrealized_pnl: null,
  weight: null,
  ...overrides,
});

describe("SSI portfolio presentation", () => {
  it("preserves a reported zero and leaves missing values unknown", () => {
    const result = portfolioSummary(snapshot({
      cash: 0,
      purchasing_power: 0,
      total_value: 0,
      total_equity: 0,
      total_value_source: "ssi-ppmmr-total-equity",
      unrealized_pnl: null,
      valuation_complete: false,
      pnl_complete: false,
      holdings: [holding()],
    }));

    expect(numericValue(0)).toBe(0);
    expect(numericValue(null)).toBeNull();
    expect(result.equity).toEqual({ value: 0, source: "ssi" });
    expect(result.purchasingPower).toBe(0);
    expect(result.cash).toBe(0);
    expect(result.marketValue).toBeNull();
    expect(result.unrealizedPnl).toBeNull();
  });

  it("uses calculated net equity only when SSI total equity is absent", () => {
    const result = portfolioSummary(snapshot({
      total_value: null,
      total_equity: null,
      total_value_source: "calculated-net-value",
      calculated_net_value: "125000",
      valuation_complete: false,
      pnl_complete: false,
    }));

    expect(result.equity).toEqual({ value: "125000", source: "calculated" });
    expect(result.marketValue).toBeNull();
  });

  it("recognizes SSI total equity reported through the account-balance endpoint", () => {
    const result = portfolioSummary(snapshot({
      total_equity: null,
      total_value: "88000",
      total_value_source: "ssi-account-balance-total-equity",
    }));

    expect(result.equity).toEqual({ value: "88000", source: "ssi" });
  });

  it("does not call an unproven total-value fallback SSI equity", () => {
    const result = portfolioSummary(snapshot({
      total_value: 0,
      total_equity: null,
      total_value_source: null,
      calculated_net_value: null,
    }));

    expect(result.equity).toEqual({ value: null, source: "missing" });
  });

  it("counts rows with complete quote and cost inputs without coercing null to zero", () => {
    const result = portfolioCoverage(snapshot({
      holdings: [
        holding({ quantity: "10", market_price: "0", average_cost: "1200" }),
        holding({ ticker: "VNM", quantity: null, market_price: "100", average_cost: "90" }),
      ],
    }));

    expect(result).toEqual({ total: 2, quoted: 1, valuationReady: 1, zeroQuantity: 0, costed: 1, pnlReady: 1, pnlRows: 0 });
  });

  it("treats a zero-quantity row as valued without requiring a quote or cost", () => {
    const result = portfolioSummary(snapshot({
      market_value: 0,
      unrealized_pnl: 0,
      holdings: [holding({ quantity: 0, average_cost: null, market_price: null, market_value: 0, unrealized_pnl: 0 })],
    }));

    expect(result.coverage).toMatchObject({ total: 1, quoted: 0, valuationReady: 1, zeroQuantity: 1, costed: 0, pnlReady: 1 });
    expect(result.valuationComplete).toBe(true);
    expect(result.marketValue).toBe(0);
    expect(result.pnlComplete).toBe(true);
    expect(result.unrealizedPnl).toBe(0);
  });

  it("keeps live-query identities separate by session and selected account", () => {
    expect(accountQueryKey(" session-a ", " 001 ")).toEqual(["portfolio-ssi-live", "session-a", "001"]);
    expect(accountQueryKey("session-a", "001")).not.toEqual(accountQueryKey("session-a", "002"));
    expect(accountQueryKey("session-a", "001")).not.toEqual(accountQueryKey("session-b", "001"));
  });

  it("describes a daily quote by trading date and observed time without calling it real-time", () => {
    const row = holding({
      price_source: "ssi-securities-summary",
      price_trading_date: "2026-10-02",
      price_as_of: null,
      price_observed_at: "2026-10-04T03:00:00.000Z",
    });

    expect(quoteSourceLabel(row)).toBe("Giá thống kê ngày SSI");
    expect(quoteDateLabel(row)).toContain("Phiên 2026-10-02");
    expect(quoteDateLabel(row)).toContain("thu thập lúc");
    expect(quoteSourceLabel(holding({ price_source: null }))).toBe("Chưa rõ nguồn giá");
  });

  it("shows fractional unit cost while preserving the exact source string for its title", () => {
    const result = unitPricePresentation("1.12345678");

    expect(result.display).toBe("1,123457");
    expect(result.raw).toBe("1.12345678");
    expect(unitPricePresentation(null)).toEqual({ display: "SSI chưa cung cấp", raw: undefined });
  });

});
