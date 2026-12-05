import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { PortfolioAssets } from "../../src/features/portfolio/PortfolioAssets";
import type { PortfolioSnapshot } from "../../src/types/api";

const snapshot: PortfolioSnapshot = {
  as_of: "2026-12-04T10:00:00Z",
  cash: "168",
  total_assets: "120168",
  total_debt: "0",
  total_equity: "119832",
  total_value: "119832",
  calculated_net_value: "120168",
  reported_market_value: "120000",
  market_value: "120000",
  purchasing_power: "-168",
  withdrawable: "0",
  realized_pnl: null,
  unrealized_pnl: "-3000",
  pnl_complete: true,
  hhi: null,
  buy_t0: "0",
  sell_t0: null,
  holdings: [],
};

function renderAssets(data: PortfolioSnapshot) {
  return renderToStaticMarkup(createElement(PortfolioAssets, { snapshot: data, sample: false }));
}

describe("SSI account assets", () => {
  it("uses SSI net assets and shows the investment field separately when provided", () => {
    const markup = renderAssets({ ...snapshot, investment_asset: "250000" });
    expect(markup).toContain('<dt>Tài sản ròng</dt><dd><strong title="119832">119.832</strong>');
    expect(markup).toContain("Tài sản đầu tư SSI báo riêng");
    expect(markup).toContain('title="250000">250.000');
  });

  it("preserves reported zero and distinguishes missing values from calculated ones", () => {
    const markup = renderAssets({ ...snapshot, total_equity: null, total_value_source: "calculated-net-value" });
    expect(markup).toContain("<dt>Tài sản ròng</dt><dd><strong>SSI chưa cung cấp</strong>");
    expect(markup).toContain('<th scope="row">T+0</th><td><strong title="0">0</strong></td><td><strong>—</strong>');
    expect(markup).toContain("Chưa có lịch sử giao dịch");
    expect(markup).not.toContain("Tài sản đầu tư SSI báo riêng");
  });
});
