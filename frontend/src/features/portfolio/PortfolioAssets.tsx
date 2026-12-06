import { Activity, Wallet } from "lucide-react";

import type { PortfolioSnapshot, PortfolioValue } from "../../types/api";
import { numericValue, portfolioSummary, unitPricePresentation } from "./portfolioPresentation";

type AssetField = {
  label: string;
  value: PortfolioValue | undefined;
};

function AssetAmount({ value, missing = "SSI chưa cung cấp" }: {
  value: PortfolioValue | undefined;
  missing?: string;
}) {
  const amount = unitPricePresentation(value);
  return <strong title={amount.raw}>{numericValue(value) == null ? missing : amount.display}</strong>;
}

export function PortfolioAssets({ snapshot, sample }: { snapshot: PortfolioSnapshot; sample: boolean }) {
  const summary = portfolioSummary(snapshot);
  const netAssets = sample || summary.equity.source === "ssi" ? summary.equity.value : null;
  const reportedTotals: AssetField[] = [
    { label: "Tài sản ròng", value: netAssets },
    { label: "Tổng tài sản", value: snapshot.total_assets },
    { label: "Tổng nợ", value: snapshot.total_debt },
  ];
  const cashAndStocks: AssetField[] = [
    { label: "Số dư tiền", value: snapshot.cash },
    { label: "Giá trị chứng khoán (LMV)", value: snapshot.reported_market_value },
    { label: "Sức mua SSI báo", value: summary.purchasingPower },
    { label: "Tiền có thể rút", value: snapshot.withdrawable },
  ];
  const cashWaiting = [
    { period: "T+0", buy: snapshot.buy_t0, sell: snapshot.sell_t0 },
    { period: "T+1", buy: snapshot.buy_t1, sell: snapshot.sell_t1 },
    { period: "T+2", buy: snapshot.buy_t2, sell: snapshot.sell_t2 },
  ];
  const hasSettlement = cashWaiting.some(({ buy, sell }) => numericValue(buy) != null || numericValue(sell) != null);
  const unmatched: AssetField[] = [
    { label: "Tiền mua chưa khớp", value: snapshot.buy_unmatched },
    { label: "Tiền bán chưa khớp", value: snapshot.sell_unmatched },
  ].filter(({ value }) => numericValue(value) != null);
  const positionPnl = summary.coverage.total > 0 ? summary.unrealizedPnl : null;
  const unrealized = numericValue(positionPnl);

  return (
    <>
      <section className="panel portfolio-assets" aria-labelledby="portfolio-assets-title">
        <div className="panel-heading">
          <h2 id="portfolio-assets-title"><Wallet size={18} aria-hidden="true" /> Tài sản tiểu khoản</h2>
          <span className="muted">{sample ? "Dữ liệu mẫu" : "Theo số liệu SSI báo"}</span>
        </div>
        <dl className="portfolio-asset-summary">
          {reportedTotals.map(({ label, value }) => (
            <div key={label}><dt>{label}</dt><dd><AssetAmount value={value} /></dd></div>
          ))}
        </dl>

        <div className="portfolio-asset-breakdown">
          <div>
            <h3>Tiền và chứng khoán</h3>
            <dl className="portfolio-asset-facts">
              {cashAndStocks.map(({ label, value }) => (
                <div key={label}><dt>{label}</dt><dd><AssetAmount value={value} /></dd></div>
              ))}
              {numericValue(snapshot.on_hold_cash) != null && (
                <div><dt>Tiền phong tỏa</dt><dd><AssetAmount value={snapshot.on_hold_cash} /></dd></div>
              )}
            </dl>
          </div>
          <div>
            <h3>Tiền mua bán chờ thanh toán</h3>
            {hasSettlement ? (
              <table className="portfolio-settlement-table" aria-label="Tiền mua bán chờ thanh toán">
                <thead><tr><th scope="col">Mốc</th><th scope="col">Tiền mua</th><th scope="col">Tiền bán</th></tr></thead>
                <tbody>
                  {cashWaiting.map(({ period, buy, sell }) => (
                    <tr key={period}>
                      <th scope="row">{period}</th>
                      <td><AssetAmount value={buy} missing="—" /></td>
                      <td><AssetAmount value={sell} missing="—" /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <p className="muted portfolio-asset-note">Chưa có số liệu chờ thanh toán từ nguồn hiện tại.</p>}
            {unmatched.length > 0 && (
              <dl className="portfolio-asset-facts">
                {unmatched.map(({ label, value }) => (
                  <div key={label}><dt>{label}</dt><dd><AssetAmount value={value} /></dd></div>
                ))}
              </dl>
            )}
          </div>
        </div>

        {!sample && (
          <div className="portfolio-products">
            {numericValue(snapshot.investment_asset) != null && (
              <dl className="portfolio-asset-facts">
                <div><dt>Tài sản đầu tư SSI báo riêng</dt><dd><AssetAmount value={snapshot.investment_asset} /></dd></div>
              </dl>
            )}
            <p className="muted portfolio-asset-note">Kết nối này chưa có số liệu riêng cho XCAP, chứng chỉ quỹ mở và tài sản ròng theo sản phẩm đầu tư.</p>
          </div>
        )}
      </section>

      <section className="panel portfolio-pnl-current" aria-labelledby="portfolio-current-pnl-title">
        <div className="panel-heading">
          <h2 id="portfolio-current-pnl-title"><Activity size={18} aria-hidden="true" /> Lãi/lỗ hiện tại</h2>
        </div>
        <dl className="portfolio-asset-facts">
          <div>
            <dt>Lãi/lỗ chưa thực hiện (ước tính)</dt>
            <dd className={unrealized == null ? undefined : unrealized < 0 ? "negative" : "positive"}>
              <AssetAmount value={positionPnl} missing={summary.coverage.total === 0 ? "Không có vị thế" : "Chưa đủ giá hoặc giá vốn"} />
            </dd>
          </div>
          <div><dt>Lãi/lỗ đã thực hiện</dt><dd><AssetAmount value={snapshot.realized_pnl} missing="Chưa có lịch sử giao dịch" /></dd></div>
        </dl>
        <p className="muted portfolio-asset-note">Lãi/lỗ chưa thực hiện tính từ giá định giá và giá vốn của các vị thế đang giữ.</p>
      </section>
    </>
  );
}
