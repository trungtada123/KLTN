import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { PortfolioAnalysisPanel } from "../../src/features/portfolio/PortfolioAnalysisPanel";
import type { PortfolioAnalysisResponse } from "../../src/api/portfolioAnalysisApi";

const result = (): PortfolioAnalysisResponse => {
  const holding = { ticker: "HPG", quantity: "1000", average_cost: "50000", market_price: "60000", market_value: "60000000", unrealized_pnl: "10000000", weight: "0.6", price_source: "sample", price_trading_date: "2026-11-16" };
  return {
    overview: { provider: "sample", account: "sample-cash", warnings: [], snapshot: { as_of: "2026-11-17T00:00:00Z", cash: "20000000", market_value: "100000000", total_value: "120000000", realized_pnl: null, unrealized_pnl: "6000000", hhi: "0.52", holdings: [holding] } },
    analysis: { status: "complete", valuation_units_status: "verified_sample", valuation_complete: true, pnl_complete: true, market_value: "100000000", priced_market_value: "100000000", unrealized_pnl: "6000000", hhi_points: "5200", top_holding: holding, top_gain: holding, top_loss: null, missing_prices: [], missing_costs: [], missing_quantities: [], notes: [] },
    answer: "",
  };
};

function render(response: PortfolioAnalysisResponse) {
  return renderToStaticMarkup(createElement(PortfolioAnalysisPanel, { source: { source: "sample", sample_case: "complete" }, initialResult: response, onResult: () => undefined, loading: false, loadError: null, onRetry: () => undefined }));
}

describe("portfolio analysis presentation", () => {
  it("labels synthetic data, shows the stock-only denominator, and exposes price evidence", () => {
    const markup = render(result());
    expect(markup).toContain("Dữ liệu mẫu");
    expect(markup).toContain("60% phần cổ phiếu");
    expect(markup).toContain("5.200");
    expect(markup).toContain("Giá giả lập của danh mục mẫu");
    expect(markup).toContain("2026-11-16");
    expect(markup).toContain("Giả định giá các mã khác giữ nguyên");
  });

  it("keeps whole-portfolio totals unknown when a holding price is absent", () => {
    const response = result();
    Object.assign(response.analysis, { valuation_complete: false, pnl_complete: false, unrealized_pnl: null, hhi_points: null, top_holding: null, missing_prices: ["FPT"] });
    const markup = render(response);
    expect(markup).toContain("Chưa có giá của FPT");
    expect(markup).toContain("Tỷ trọng toàn danh mục còn thiếu căn cứ");
    expect(markup).toContain("Chưa đủ dữ liệu");
    expect(markup).not.toContain("60% phần cổ phiếu");
  });

  it("shows the reason for an unsupported position and disables stock simulation", () => {
    const response = result();
    response.analysis = { status: "unsupported", holdings: [], notes: ["Chưa hỗ trợ vị thế có số lượng âm."] } as unknown as PortfolioAnalysisResponse["analysis"];
    const markup = render(response);
    expect(markup).toContain("Chưa hỗ trợ vị thế có số lượng âm");
    expect(markup).not.toContain("undefined");
    expect(markup).not.toContain("60% phần cổ phiếu");
    expect(markup).toContain("disabled=\"\">Tính tác động");
  });
});
