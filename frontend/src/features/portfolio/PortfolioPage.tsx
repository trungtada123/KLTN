import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";

import { marketApi } from "../../api/marketApi";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });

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
    const firstAccount = accountsQuery.data?.[0];
    if (!accountNo && firstAccount) {
      setAccountNo(firstAccount.account_no);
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
  const query = useQuery({ queryKey: ["portfolio-overview"], queryFn: marketApi.portfolio });

  if (query.isLoading) return <main className="page-shell"><p className="muted">Đang tải portfolio...</p></main>;
  if (query.isError && !liveMutation.data) return <main className="page-shell"><p className="error-banner">Không thể tải portfolio.</p></main>;

  const snapshot = liveMutation.data?.snapshot ?? query.data!.snapshot;
  const account = liveMutation.data?.account ?? query.data!.account;
  const provider = liveMutation.data?.provider ?? query.data!.provider;
  function submitImport(event: FormEvent) {
    event.preventDefault();
    importMutation.mutate();
  }

  return <main className="page-shell portfolio-page">
    <div className="page-heading"><div><p className="eyebrow">SSI Trading / read-only</p><h1>Portfolio</h1><p className="muted">Tài khoản {account} · snapshot {snapshot.as_of.slice(0, 16).replace("T", " ")} UTC</p></div><span className="status-pill"><span className="status-dot" />{provider === "fixture" ? "Fixture · chưa gọi tài khoản thật" : "SSI · read-only"}</span></div>
    <form className="panel import-form" onSubmit={submitImport}>
      <div className="panel-heading"><div><p className="eyebrow">Account snapshot</p><h2>Đồng bộ từ SSI Trading</h2></div><span className="muted">Token chỉ ở server</span></div>
      <div className="import-fields"><div className="session-state">{sessionId ? <><span className="connected">Phiên Trading đã xác thực</span><small className="muted">Session được giữ server-side</small></> : <><span className="muted">Chưa có phiên Trading</span><Link className="ticker-link" to="/connections">Mở Kết nối SSI để xác thực OTP →</Link></>}</div><label>Account No{accountsQuery.data && accountsQuery.data.length > 0 ? <select value={accountNo} onChange={(event) => setAccountNo(event.target.value)} required>{accountsQuery.data.map((account) => <option key={account.account_no} value={account.account_no}>{account.account_no}{account.account_type ? ` · ${account.account_type}` : ""}</option>)}</select> : <input value={accountNo} onChange={(event) => setAccountNo(event.target.value)} placeholder="Nhập Account No SSI" required />}</label><button type="button" disabled={liveMutation.isPending || !sessionId.trim() || !accountNo.trim()} onClick={() => liveMutation.mutate()}>{liveMutation.isPending ? "Đang đọc SSI..." : "Xem dữ liệu SSI live"}</button><button type="submit" disabled={importMutation.isPending || !sessionId.trim() || !accountNo.trim()}>{importMutation.isPending ? "Đang đồng bộ..." : "Lưu snapshot"}</button></div>
      {accountsQuery.isError && <p className="notice">Chưa khám phá được tài khoản SSI; có thể nhập Account No thủ công.</p>}
      {importMutation.isError && <p className="error-banner">{importMutation.error instanceof Error ? importMutation.error.message : "Không thể đồng bộ portfolio"}</p>}
      {importMutation.isSuccess && <p className="notice">Đã nhận snapshot SSI ({importMutation.data.holdings_seen} vị thế).</p>}
      {liveMutation.isError && <p className="error-banner">{liveMutation.error instanceof Error ? liveMutation.error.message : "Không thể đọc portfolio SSI"}</p>}
      {liveMutation.isSuccess && <p className="notice">Đang hiển thị dữ liệu SSI Trading live; chưa ghi vào database.</p>}
    </form>
    <div className="metric-grid summary-grid"><div className="metric"><span>Tổng tài sản</span><strong>{money.format(snapshot.total_value)} đ</strong></div><div className="metric"><span>Tiền mặt</span><strong>{money.format(snapshot.cash)} đ</strong></div><div className="metric"><span>Giá trị cổ phiếu</span><strong>{money.format(snapshot.market_value)} đ</strong></div><div className="metric"><span>Unrealized PnL</span><strong className={snapshot.unrealized_pnl >= 0 ? "positive" : "negative"}>{money.format(snapshot.unrealized_pnl)} đ</strong></div></div>
    <section className="panel"><div className="panel-heading"><h2>Phân bổ danh mục</h2><span className="muted">HHI {(Number(snapshot.hhi) * 10000).toFixed(0)} / 10.000</span></div><div className="allocation-list">{snapshot.holdings.map((holding) => <div className="allocation-row" key={holding.ticker}><div className="allocation-label"><strong>{holding.ticker}</strong><span>{(Number(holding.weight) * 100).toFixed(1)}%</span></div><div className="allocation-track"><i style={{ width: `${Math.min(100, Number(holding.weight) * 100)}%` }} /></div><div className="allocation-value">{money.format(holding.market_value)} đ</div></div>)}</div></section>
    <section className="panel"><div className="panel-heading"><h2>Chi tiết vị thế</h2><span className="muted">Tính từ transaction ledger</span></div><div className="table-wrap compact"><table><thead><tr><th>Mã</th><th className="number">Khối lượng</th><th className="number">Giá vốn</th><th className="number">Giá hiện tại</th><th className="number">PnL</th></tr></thead><tbody>{snapshot.holdings.map((holding) => <tr key={holding.ticker}><td className="ticker-link">{holding.ticker}</td><td className="number">{money.format(holding.quantity)}</td><td className="number">{money.format(holding.average_cost)}</td><td className="number">{money.format(holding.market_price)}</td><td className={`number ${holding.unrealized_pnl >= 0 ? "positive" : "negative"}`}>{money.format(holding.unrealized_pnl)} đ</td></tr>)}</tbody></table></div></section>
    <p className="notice">{liveMutation.data ? "ssi-trading · dữ liệu live" : query.data!.warnings.join(" · ")}</p>
  </main>;
}
