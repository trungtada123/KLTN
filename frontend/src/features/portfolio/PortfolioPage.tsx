import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import {
  Wallet,
  Banknote,
  TrendingUp,
  TrendingDown,
  PieChart,
  ShieldCheck,
  RefreshCw,
  Layers,
  Save,
  ArrowRight,
  AlertCircle
} from "lucide-react";

import { marketApi } from "../../api/marketApi";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });
const optionalMoney = (value: number | null | undefined) =>
  value == null ? "Không được SSI cung cấp" : `${money.format(value)} đ`;
const optionalNumber = (value: number | null | undefined) =>
  value == null ? "Không được SSI cung cấp" : money.format(value);
const optionalSum = (...values: Array<number | null | undefined>) =>
  values.every((value) => value == null)
    ? "Không được SSI cung cấp"
    : money.format(values.reduce<number>((total, value) => total + (value ?? 0), 0));

function formatProviderWarning(warning: string): string {
  if (warning === "ssi_latest_close_used_for_market_value") return "Giá trị danh mục được tính theo giá đóng cửa gần nhất";
  if (warning === "market_value_and_pnl_exclude_positions_without_price") return "Một số vị thế chưa có giá thị trường nên chưa tính vào giá trị và PnL";
  if (warning === "ssi_ppmmr_unavailable") return "SSI chưa cung cấp dữ liệu sức mua và margin nâng cao";
  if (warning.startsWith("ssi_latest_close_unavailable:")) return "Chưa có giá đóng cửa gần nhất cho một số mã trong danh mục";
  if (warning === "ssi_capture_storage_unavailable") return "Chưa lưu được bản đối soát cục bộ";
  return "Có cảnh báo đối soát từ SSI cần được kiểm tra";
}

export function PortfolioPage() {
  const queryClient = useQueryClient();
  const [sessionId, setSessionId] = useState(() =>
    typeof window === "undefined" ? "" : sessionStorage.getItem("ssiTradingSessionId") ?? "",
  );
  const [accountNo, setAccountNo] = useState("");
  const accountsQuery = useQuery({
    queryKey: ["ssi-accounts", sessionId.trim()],
    queryFn: () => marketApi.ssiAccounts(sessionId.trim()),
    enabled: sessionId.trim().length > 0,
    retry: false,
  });

  useEffect(() => {
    if (!accountNo && accountsQuery.data?.length) {
      // SSI commonly exposes equity positions and consolidated cash in the
      // Cash sub-account, while the Margin shell can be empty. Prefer Cash;
      // the user can still select another account explicitly.
      const preferred = accountsQuery.data.find((item) =>
        item.account_type?.toUpperCase() === "CASH",
      ) ?? accountsQuery.data.find((item) =>
        item.account_type?.toUpperCase() !== "DERIVATIVE",
      ) ?? accountsQuery.data[0];
      if (preferred) setAccountNo(preferred.account_no);
    }
  }, [accountNo, accountsQuery.data]);

  const importMutation = useMutation({
    mutationFn: () => marketApi.importSsiPortfolio(sessionId.trim(), accountNo.trim()),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["portfolio-overview"] });
    },
  });
  const liveMutation = useMutation({
    mutationFn: () => marketApi.ssiOverview(sessionId.trim(), accountNo.trim()),
  });
  useEffect(() => {
    // Once OTP and account discovery have completed, show the provider data
    // automatically. The mutation runs once per account/session pair; the
    // explicit button remains available for a manual refresh.
    if (sessionId.trim() && accountNo.trim() && !liveMutation.data && !liveMutation.isPending) {
      liveMutation.mutate();
    }
  }, [accountNo, sessionId]);
  const query = useQuery({ queryKey: ["portfolio-overview"], queryFn: marketApi.portfolio });
  // A stored Trading session is enough to select the live-mode shell. Do not
  // render the fixture while account discovery is still in flight (or failed).
  const hasSsiSelection = sessionId.trim().length > 0;

  if (query.isLoading) {
    return (
      <main className="page-shell">
        <p className="muted" style={{ padding: "40px 0" }}>
          Đang tải danh mục đầu tư...
        </p>
      </main>
    );
  }

  if (!sessionId.trim() && query.data?.provider === "fixture") {
    return (
      <main className="page-shell portfolio-page">
        <section className="state-panel state-loading" aria-labelledby="portfolio-empty-title">
          <div className="state-mark"><ShieldCheck size={22} /></div>
          <div>
            <p className="state-label">Portfolio / chờ nguồn dữ liệu</p>
            <h2 id="portfolio-empty-title">Danh mục thật đang chờ phiên SSI</h2>
            <p className="muted">Xác thực OTP một lần để đọc số dư, vị thế và tỷ trọng từ SSI Trading ở chế độ chỉ xem.</p>
            <Link className="secondary-button" to="/connections">
              Mở Kết nối SSI <ArrowRight size={14} />
            </Link>
          </div>
        </section>
      </main>
    );
  }

  // Never replace a failed/unfinished SSI read with the fixture snapshot.
  // Doing so made the page show plausible but completely unrelated prices
  // (101,388 / 17,102 / ...) after a live request failed.
  if (hasSsiSelection && !liveMutation.data) {
    return (
      <main className="page-shell">
        <div className={liveMutation.isError ? "error-banner" : "notice"} style={{ marginTop: 40 }}>
          {liveMutation.isPending
            ? "Đang đọc dữ liệu trực tiếp từ SSI..."
            : liveMutation.error instanceof Error
              ? liveMutation.error.message
              : "Chưa đọc được dữ liệu SSI. Vui lòng bấm Xem dữ liệu Live để thử lại."}
        </div>
        {liveMutation.isError && (
          <button className="primary-button" type="button" onClick={() => liveMutation.mutate()}>
            Thử đọc lại dữ liệu SSI
          </button>
        )}
      </main>
    );
  }

  if (query.isError && !liveMutation.data) {
    return (
      <main className="page-shell">
        <div className="error-banner">Không thể tải dữ liệu danh mục đầu tư.</div>
      </main>
    );
  }

  const snapshot = liveMutation.data?.snapshot ?? query.data!.snapshot;
  const account = liveMutation.data?.account ?? query.data!.account;
  const provider = liveMutation.data?.provider ?? query.data!.provider;

  function submitImport(event: FormEvent) {
    event.preventDefault();
    importMutation.mutate();
  }

  const isPnlPositive = snapshot.unrealized_pnl >= 0;
  const pnlComplete = snapshot.pnl_complete !== false;
  const ppmmrEntries = Object.entries(snapshot.ppmmr ?? {});
  const ppmmrProvidedCount = ppmmrEntries.filter(([, value]) => value != null).length;
  const accountBalanceFields: Array<[string, string, number | null | undefined]> = [
    ["accountBalance", "Số dư tài khoản", snapshot.cash],
    ["withdrawable", "Được rút", snapshot.withdrawable],
    ["totalDebt", "Tổng nợ", snapshot.total_debt],
    ["interestLoan", "Lãi vay", snapshot.interest_loan],
    ["overdueFeeLoan", "Phí vay quá hạn", snapshot.overdue_fee_loan],
    ["onHoldCash", "Tiền phong tỏa", snapshot.on_hold_cash],
    ["sellUnmatched", "Tiền bán chưa khớp", snapshot.sell_unmatched],
    ["sellT0", "Tiền bán T0", snapshot.sell_t0],
    ["sellT1", "Tiền bán T1", snapshot.sell_t1],
    ["sellT2", "Tiền bán T2", snapshot.sell_t2],
    ["buyUnmatched", "Tiền mua chưa khớp", snapshot.buy_unmatched],
    ["buyT0", "Tiền mua T0", snapshot.buy_t0],
    ["buyT1", "Tiền mua T1", snapshot.buy_t1],
    ["buyT2", "Tiền mua T2", snapshot.buy_t2],
    ["advancedCashT0", "Ứng trước T0", snapshot.advanced_cash_t0],
    ["advancedCashT1", "Ứng trước T1", snapshot.advanced_cash_t1],
    ["holdSubscription", "Tiền đăng ký chờ xử lý", snapshot.hold_subscription],
    ["dividend", "Cổ tức tiền", snapshot.dividend],
  ];
  const accountBalanceProvidedCount = accountBalanceFields.filter(([, , value]) => value != null).length;

  return (
    <main className="page-shell portfolio-page">
      <div className="page-heading">
        <div>
          <h1>Danh mục Đầu tư</h1>
          <p className="muted">
            Tài khoản <strong>{account}</strong>. Snapshot lúc {new Date(snapshot.as_of).toLocaleString("vi-VN")}
          </p>
        </div>
        <span className="status-pill">
          <span className="status-dot" />
          {provider === "fixture"
            ? "Mô phỏng (Mock Dataset)"
            : "SSI Trading (Read-only)"}
        </span>
      </div>

      <div className="read-only-strip"><ShieldCheck size={16} /> Dữ liệu snapshot, chỉ xem. Astro Fi không gửi lệnh giao dịch.</div>

      <div className="market-overview">
        <div className="overview-card overview-primary">
          <span>
            <Wallet size={15} /> Tổng tài sản NAV
          </span>
          <strong>{money.format(snapshot.total_value)} đ</strong>
          <em>Toàn bộ tiền mặt + giá trị cổ phiếu</em>
        </div>

        <div className="overview-card">
          <span>
            <Banknote size={15} /> Tiền mặt khả dụng
          </span>
          <strong>{money.format(snapshot.cash)} đ</strong>
          <em>Sẵn sàng giải ngân mua mới</em>
        </div>

        <div className="overview-card">
          <span><Layers size={15} /> Tổng tài sản SSI</span>
          <strong>{optionalMoney(snapshot.total_assets)}</strong>
          <em>Tổng tài sản theo SSI</em>
        </div>

        <div className="overview-card">
          <span>
            <Layers size={15} /> Giá trị cổ phiếu
          </span>
          <strong>{money.format(snapshot.market_value)} đ</strong>
          <em>{snapshot.holdings.length} mã đang nắm giữ</em>
        </div>

        <div className="overview-card">
          <span>
            {isPnlPositive ? <TrendingUp size={15} /> : <TrendingDown size={15} />} Lợi nhuận tạm tính
          </span>
          <strong className={pnlComplete ? (isPnlPositive ? "positive" : "negative") : ""}>
            {pnlComplete
              ? `${isPnlPositive ? "+" : ""}${money.format(snapshot.unrealized_pnl)} đ`
              : "Chưa đủ giá SSI"}
          </strong>
          <em>Unrealized PnL danh mục</em>
        </div>
      </div>

      {liveMutation.data && (
        <section className="panel" style={{ marginBottom: 24 }}>
          <div className="panel-heading">
            <h2><Banknote size={18} color="var(--brand)" /> Chi tiết số dư SSI</h2>
            <span className="muted" style={{ fontSize: "0.82rem" }}>Dữ liệu từ accountBalance</span>
          </div>
          <div className="market-overview compact-metrics">
            <div className="overview-card"><span>Được rút</span><strong>{optionalMoney(snapshot.withdrawable)}</strong></div>
            <div className="overview-card"><span>Nợ hiện tại</span><strong>{optionalMoney(snapshot.total_debt)}</strong></div>
            <div className="overview-card"><span>Tiền phong tỏa</span><strong>{optionalMoney(snapshot.on_hold_cash)}</strong></div>
            <div className="overview-card"><span>Sức mua T0</span><strong>{optionalMoney(snapshot.buy_t0)}</strong></div>
            <div className="overview-card"><span>Lãi vay</span><strong>{optionalMoney(snapshot.interest_loan)}</strong></div>
            <div className="overview-card"><span>Tiền bán chờ khớp</span><strong>{optionalMoney(snapshot.sell_unmatched)}</strong></div>
            <div className="overview-card"><span>Tiền mua chờ khớp</span><strong>{optionalMoney(snapshot.buy_unmatched)}</strong></div>
            <div className="overview-card"><span>Ứng trước T0/T1</span><strong>{
              snapshot.advanced_cash_t0 == null && snapshot.advanced_cash_t1 == null
                ? "Không được SSI cung cấp"
                : `${money.format((snapshot.advanced_cash_t0 ?? 0) + (snapshot.advanced_cash_t1 ?? 0))} đ`
            }</strong></div>
            <div className="overview-card"><span>Số dư ngân hàng</span><strong>{optionalMoney(snapshot.bank_balance)}</strong></div>
            <div className="overview-card"><span>Tài sản bảo đảm</span><strong>{optionalMoney(snapshot.collateral_asset)}</strong></div>
            <div className="overview-card"><span>Giá trị khoản vay</span><strong>{optionalMoney(snapshot.loan_value)}</strong></div>
            <div className="overview-card"><span>Phí SSI</span><strong>{optionalMoney(snapshot.fees)}</strong></div>
            <div className="overview-card"><span>Lãi SSI</span><strong>{optionalMoney(snapshot.interest_ssi)}</strong></div>
            <div className="overview-card"><span>Lãi SPV</span><strong>{optionalMoney(snapshot.interest_spv)}</strong></div>
            <div className="overview-card"><span>Trách nhiệm SSI</span><strong>{optionalMoney(snapshot.liability_ssi)}</strong></div>
            <div className="overview-card"><span>Equity SSI</span><strong>{optionalMoney(snapshot.equity)}</strong></div>
            <div className="overview-card"><span>LMV không margin</span><strong>{optionalMoney(snapshot.lmv_non_marginable)}</strong></div>
          </div>
          <details style={{ marginTop: 16 }}>
            <summary>
              Chi tiết số dư: {accountBalanceProvidedCount}/{accountBalanceFields.length} trường SSI cung cấp
            </summary>
            <div className="table-wrap compact" style={{ marginTop: 8 }}>
              <table>
                <thead>
                  <tr>
                    <th>Trường SSI</th>
                    <th>Ý nghĩa</th>
                    <th className="number">Giá trị</th>
                  </tr>
                </thead>
                <tbody>
                  {accountBalanceFields.map(([field, label, value]) => (
                    <tr key={field}>
                      <td><code>{field}</code></td>
                      <td>{label}</td>
                      <td className="number">{optionalMoney(value)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
          {snapshot.ppmmr && <div className="notice" style={{ marginTop: 12 }}>
            Sức mua: <strong>{optionalMoney(snapshot.ppmmr.purchasingPower == null ? null : Number(snapshot.ppmmr.purchasingPower))}</strong>{" — "}Tỷ lệ margin: <strong>{snapshot.ppmmr.marginRatio == null ? "Không được SSI cung cấp" : Number(snapshot.ppmmr.marginRatio).toFixed(2)}</strong>
          </div>}
          {liveMutation.data?.provider_fields?.ppmmr === false && (
            <div className="notice warning" style={{ marginTop: 12 }}>
              <AlertCircle size={16} />
              <span>SSI không trả dữ liệu sức mua nâng cao cho tiểu khoản này. Các chỉ số margin không được suy đoán thành 0.</span>
            </div>
          )}
          {ppmmrEntries.length > 0 && (
            <details style={{ marginTop: 16 }}>
              <summary>
                Chi tiết sức mua và margin: {ppmmrProvidedCount}/{ppmmrEntries.length} trường SSI cung cấp
              </summary>
              <p className="muted" style={{ marginTop: 8 }}>
                Các giá trị thiếu được hiển thị rõ, không chuyển thành 0.
              </p>
              <div className="table-wrap compact">
                <table>
                  <thead>
                    <tr>
                      <th>Trường SSI</th>
                      <th className="number">Giá trị trả về</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ppmmrEntries.map(([field, value]) => (
                      <tr key={field}>
                        <td><code>{field}</code></td>
                        <td className="number">
                          {value == null
                            ? "Không được SSI cung cấp"
                            : typeof value === "number"
                              ? money.format(value)
                              : value}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </section>
      )}

      {/* Form đồng bộ SSI */}
      <form className="panel import-form" onSubmit={submitImport}>
        <div className="panel-heading">
          <h2>
            <RefreshCw size={18} color="var(--brand)" /> Đồng bộ dữ liệu từ SSI Trading
          </h2>
          <span className="brand-tagline">Token lưu trữ an toàn Server-side</span>
        </div>

        <div className="import-fields">
          <div className="session-state">
            <label style={{ fontSize: "0.78rem" }}>Trạng thái phiên</label>
            {sessionId ? (
              <span className="connected">
                <ShieldCheck size={16} /> Phiên SSI Trading đã xác thực
              </span>
            ) : (
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <span className="muted" style={{ fontSize: "0.82rem" }}>
                  Chưa xác thực OTP.
                </span>
                <Link
                  className="ticker-link"
                  to="/connections"
                  style={{ fontSize: "0.78rem", padding: "2px 6px" }}
                >
                  Kết nối SSI →
                </Link>
              </div>
            )}
          </div>

          <label>
            Số tài khoản (Account No)
            {accountsQuery.data && accountsQuery.data.length > 0 ? (
              <select
                value={accountNo}
                onChange={(event) => setAccountNo(event.target.value)}
                required
              >
                {accountsQuery.data.map((account) => (
                  <option key={account.account_no} value={account.account_no}>
                    {account.account_no}
                    {account.account_type ? ` (${account.account_type})` : ""}
                  </option>
                ))}
              </select>
            ) : (
              <input
                value={accountNo}
                onChange={(event) => setAccountNo(event.target.value)}
                placeholder="Nhập Account No SSI"
                required
              />
            )}
          </label>

          <button
            type="button"
            className="secondary-button"
            disabled={liveMutation.isPending || !sessionId.trim() || !accountNo.trim()}
            onClick={() => liveMutation.mutate()}
          >
            {liveMutation.isPending ? "Đang đọc SSI..." : "Xem dữ liệu Live"}
          </button>

          <button
            type="submit"
            disabled={importMutation.isPending || !sessionId.trim() || !accountNo.trim()}
          >
            <Save size={15} />
            <span>{importMutation.isPending ? "Đang đồng bộ..." : "Lưu snapshot"}</span>
          </button>
        </div>

        {accountsQuery.isError && (
          <div className="notice warning">
            <AlertCircle size={16} />
            <span>Chưa tự động nhận diện tài khoản SSI; vui lòng nhập Account No thủ công.</span>
          </div>
        )}
        {importMutation.isError && (
          <div className="error-banner">
            <AlertCircle size={16} />
            <span>{importMutation.error instanceof Error ? importMutation.error.message : "Không thể đồng bộ"}</span>
          </div>
        )}
        {importMutation.isSuccess && (
          <div className="notice">
            <ShieldCheck size={16} />
            <span>Đã ghi nhận snapshot mới từ SSI ({importMutation.data.holdings_seen} vị thế).</span>
          </div>
        )}
        {liveMutation.isError && (
          <div className="error-banner">
            <AlertCircle size={16} />
            <span>{liveMutation.error instanceof Error ? liveMutation.error.message : "Không thể đọc dữ liệu"}</span>
          </div>
        )}
        {liveMutation.isSuccess && (
          <div className="notice">
            <ShieldCheck size={16} />
            <span>Đang hiển thị dữ liệu live từ SSI Trading; chưa ghi vào database.</span>
          </div>
        )}
        {liveMutation.isSuccess && snapshot.holdings.length === 0 && (
          <div className="notice warning">
            <AlertCircle size={16} />
            <span>Tài khoản hiện không có cổ phiếu. Dữ liệu số dư vẫn được lấy trực tiếp từ SSI.</span>
          </div>
        )}
      </form>

      {/* Phân bổ danh mục */}
      <section className="allocation-plane" style={{ marginBottom: 32 }}>
        <div className="panel-heading">
          <h2>
            <PieChart size={18} color="var(--brand)" /> Phân bổ tỷ trọng Danh mục
          </h2>
          <span className="muted" style={{ fontSize: "0.82rem" }}>
            Độ tập trung danh mục HHI: <strong>{(Number(snapshot.hhi) * 10000).toFixed(0)}</strong> / 10.000
          </span>
        </div>
        <div className="allocation-list">
          {snapshot.holdings.length === 0 && (
            <p className="muted">Không có tỷ trọng để phân bổ vì tài khoản hiện không có cổ phiếu.</p>
          )}
          {snapshot.holdings.map((holding) => (
            <div className="allocation-row" key={holding.ticker}>
              <div className="allocation-label">
                <strong>{holding.ticker}</strong>
                <span>{(Number(holding.weight) * 100).toFixed(1)}%</span>
              </div>
              <div className="allocation-track">
                <i style={{ width: `${Math.min(100, Number(holding.weight) * 100)}%` }} />
              </div>
              <div className="allocation-value">{money.format(holding.market_value)} đ</div>
            </div>
          ))}
        </div>
      </section>

      {/* Chi tiết vị thế */}
      <section className="holdings-plane">
        <div className="panel-heading">
          <h2>
            <Layers size={18} color="var(--brand)" /> Vị thế đang nắm giữ
          </h2>
          <span className="muted" style={{ fontSize: "0.82rem" }}>
            Dữ liệu vị thế trực tiếp từ SSI Trading
          </span>
        </div>
        <div className="table-wrap compact">
          <table>
            <thead>
              <tr>
                <th>Mã CK</th>
                <th className="number">Khối lượng</th>
                <th className="number">Bán được</th>
                <th className="number">Bị khóa</th>
                <th className="number">Mua chờ</th>
                <th className="number">Bán chờ</th>
                <th className="number">Giá vốn TB</th>
                <th className="number">Giá thị trường</th>
                <th className="number">Lãi / Lỗ (PnL)</th>
              </tr>
            </thead>
            <tbody>
              {snapshot.holdings.length === 0 && (
                <tr>
                  <td colSpan={9} className="muted" style={{ textAlign: "center" }}>
                    Tài khoản hiện không có cổ phiếu.
                  </td>
                </tr>
              )}
              {snapshot.holdings.map((holding) => {
                const isHoldingProfit = holding.unrealized_pnl != null && holding.unrealized_pnl >= 0;
                return (
                  <tr key={holding.ticker}>
                    <td>
                      <Link className="ticker-link" to={`/asset/${holding.ticker}`}>
                        {holding.ticker}
                      </Link>
                    </td>
                    <td className="number">{money.format(holding.quantity)}</td>
                    <td className="number">{optionalNumber(holding.sellable_quantity)}</td>
                    <td className="number">{optionalSum(holding.block_quantity, holding.restricted_quantity)}</td>
                    <td className="number">{optionalSum(holding.buying_quantity, holding.bought_quantity)}</td>
                    <td className="number">{optionalSum(holding.selling_quantity, holding.sold_quantity)}</td>
                    <td className="number">{money.format(holding.average_cost)} đ</td>
                    <td className="number">
                      <strong>
                        {holding.market_price == null
                          ? "Chưa có dữ liệu SSI"
                          : `${money.format(holding.market_price)} đ`}
                      </strong>
                    </td>
                    <td className="number">
                      <span className={`price-pill ${holding.unrealized_pnl == null ? "" : isHoldingProfit ? "up" : "down"}`}>
                        {holding.unrealized_pnl == null
                          ? "Chưa đủ giá SSI"
                          : `${isHoldingProfit ? "+" : ""}${money.format(holding.unrealized_pnl)} đ`}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {snapshot.holdings.length > 0 && (
          <details style={{ marginTop: 16 }}>
            <summary>Thông tin vị thế bổ sung</summary>
            <div className="table-wrap compact" style={{ marginTop: 8 }}>
              <table>
                <thead>
                  <tr>
                    <th>Mã CK</th>
                    <th className="number">Cổ tức</th>
                    <th className="number">Bán T1</th>
                    <th className="number">Bán T2</th>
                    <th className="number">Thế chấp</th>
                    <th className="number">Hạn chế</th>
                  </tr>
                </thead>
                <tbody>
                  {snapshot.holdings.map((holding) => (
                    <tr key={holding.ticker}>
                      <td><strong>{holding.ticker}</strong></td>
                      <td className="number">{optionalNumber(holding.dividend_quantity)}</td>
                      <td className="number">{optionalNumber(holding.t1_sell_quantity)}</td>
                      <td className="number">{optionalNumber(holding.t2_sell_quantity)}</td>
                      <td className="number">{optionalNumber(holding.mortgage_quantity)}</td>
                      <td className="number">{optionalNumber(holding.restricted_quantity)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </section>

      <p className="notice" style={{ marginTop: 24 }}>
        <ShieldCheck size={16} />
        <span>
          {(liveMutation.data?.warnings ?? query.data!.warnings).length > 0
            ? (liveMutation.data?.warnings ?? query.data!.warnings).map(formatProviderWarning).join(". ")
            : "Đang đối soát trực tiếp với SSI Trading."}
        </span>
      </p>
    </main>
  );
}
