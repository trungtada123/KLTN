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
import { ensurePrivateSession, endPrivateSession, privateSessionEvent, rememberedPrivateActor, type PrivateSession } from "../../api/privateSession";
import { portfolioAnalysisApi, type PortfolioAnalysisSource, type SampleCase } from "../../api/portfolioAnalysisApi";
import type { Holding, PortfolioSnapshot, PortfolioValue, SsiAccount } from "../../types/api";
import { numericValue, portfolioSummary, quoteDateLabel, quoteSourceLabel, unitPricePresentation } from "./portfolioPresentation";
import { PortfolioAnalysisPanel } from "./PortfolioAnalysisPanel";
import { restoreTradingSession } from "../../api/ssiSessionApi";
import { useAuth } from "../auth/AuthSession";

const money = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 6 });
const quantity = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 3 });
function PortfolioHeading() {
  return <header className="concept-page-heading"><div><p className="concept-eyebrow">Tài sản của bạn</p><h1>Danh mục đầu tư</h1><p className="concept-page-subtitle">Xem vị thế và giá trị tài sản của đúng tiểu khoản SSI đã chọn.</p></div><span className="concept-source-state"><ShieldCheck size={15}/> SSI Trading · chỉ xem</span></header>;
}
const rawValueTitle = (value: PortfolioValue | undefined) =>
  value == null || value === "" ? undefined : String(value);
const formattedMoney = (value: PortfolioValue | undefined) => {
  const numberValue = numericValue(value);
  return numberValue == null
    ? "Chưa đủ dữ liệu"
    : money.format(numberValue);
};
const formattedProviderMoney = (value: PortfolioValue | undefined) => {
  const numberValue = numericValue(value);
  return numberValue == null ? "SSI chưa cung cấp" : money.format(numberValue);
};
const formattedQuotePrice = (value: PortfolioValue | undefined) => {
  const numberValue = numericValue(value);
  return numberValue == null ? "Chưa có giá SSI" : money.format(numberValue);
};
const formattedQuantity = (value: PortfolioValue | undefined) => {
  const numberValue = numericValue(value);
  return numberValue == null
    ? "SSI chưa cung cấp"
    : quantity.format(numberValue);
};

function AccountSelector({
  accountNo,
  accounts,
  discoveryPending,
  onChange,
}: {
  accountNo: string;
  accounts?: SsiAccount[];
  discoveryPending: boolean;
  onChange: (value: string) => void;
}) {
  const hasAccounts = Boolean(accounts?.length);
  const accountIsKnown = !hasAccounts || accounts!.some((account) => account.account_no === accountNo);

  return (
    <label>
      Tiểu khoản SSI
      {hasAccounts ? (
        <select
          aria-label="Tiểu khoản SSI"
          value={accountIsKnown ? accountNo : ""}
          onChange={(event) => onChange(event.target.value)}
          required
        >
          <option value="" disabled>Chọn tiểu khoản</option>
          {accounts!.map((account) => (
            <option key={account.account_no} value={account.account_no}>
              {account.account_no}{account.account_type ? ` (${account.account_type})` : ""}
            </option>
          ))}
        </select>
      ) : discoveryPending ? (
        <span className="muted">Đang nhận diện tiểu khoản SSI…</span>
      ) : (
        <input
          aria-label="Tiểu khoản SSI"
          value={accountNo}
          onChange={(event) => onChange(event.target.value)}
          placeholder="Nhập Account No SSI"
          required
        />
      )}
    </label>
  );
}

function formatProviderWarning(warning: string): string {
  if (warning === "synthetic_sample_data") return "Dữ liệu giả lập dùng để thử chức năng Danh mục.";
  if (warning === "derivative_equity_valuation_not_applied") return "Tài khoản phái sinh được hiển thị theo dữ liệu gốc SSI; chưa quy đổi thành giá trị danh mục hoặc lãi/lỗ cổ phiếu.";
  if (warning.startsWith("source_conflict:")) {
    const field = warning.split(":")[1];
    return `SSI trả trường ${field ?? "số dư"} khác nhau giữa endpoint số dư và PPMMR; các giá trị được giữ riêng theo nguồn.`;
  }
  if (warning === "ssi_daily_summary_price_used") return "Một số mã dùng giá từ thống kê ngày SSI; xem ngày giao dịch và thời điểm thu thập trong bảng.";
  if (warning === "ssi_quote_older_than_seven_days") return "Một số giá SSI đã quá 7 ngày và cần được xem là dữ liệu cũ.";
  if (warning === "ssi_latest_close_used_for_market_value") return "Một số mã dùng giá thống kê SSI gần nhất.";
  if (warning === "market_value_and_pnl_exclude_positions_without_price") return "Một số vị thế chưa đủ dữ liệu giá để tính giá trị và lãi/lỗ";
  if (warning === "ssi_ppmmr_unavailable") return "SSI chưa cung cấp dữ liệu sức mua và margin nâng cao";
  if (warning.startsWith("ssi_latest_close_unavailable:")) return "Chưa có giá SSI cho một số mã trong danh mục";
  if (warning.startsWith("quote_missing:") || warning.startsWith("invalid_quote:")) return "Chưa có giá hợp lệ cho một số mã; tổng định giá có thể chưa đầy đủ.";
  if (warning.startsWith("cost_basis_missing:") || warning.startsWith("missing_field:") && warning.endsWith(".costPrice")) return "SSI chưa cung cấp giá vốn hợp lệ cho một số mã; lãi/lỗ chưa đầy đủ.";
  if (warning.startsWith("quantity_missing:") || warning.startsWith("missing_field:") && warning.endsWith(".quantity")) return "SSI chưa cung cấp khối lượng hợp lệ cho một số mã; định giá và tỷ trọng chưa đầy đủ.";
  if (warning === "derived_market_value_differs_from_reported_lmv") return "Tổng giá trị tính từ số lượng × giá khác LMV SSI báo cáo; xem số SSI và số tính riêng trong phần đối chiếu.";
  if (warning === "calculated_net_value_differs_from_reported_total_equity") return "Equity ròng tự tính khác TotalEquity SSI; xem chênh lệch trong phần đối chiếu.";
  if (warning === "valuation_incomplete") return "Định giá chưa đầy đủ cho toàn bộ vị thế.";
  if (warning === "pnl_incomplete") return "Lãi/lỗ chưa thực hiện chưa đầy đủ cho toàn bộ vị thế.";
  if (warning === "legacy_provider_snapshot_unverified") return "Một số trường trong snapshot cũ chưa có nguồn SSI được xác minh.";
  if (warning === "duplicate_identical_position_row_deduplicated") return "SSI trả dòng vị thế trùng khớp; dòng trùng đã được gộp khi tổng hợp.";
  if (warning === "allocation_undefined_no_equity_positions" || warning === "allocation_denominator_unavailable") return "Chưa đủ cơ sở để tính tỷ trọng cổ phiếu.";
  if (warning === "allocation_undefined_for_negative_position_value") return "Chưa thể tính tỷ trọng cổ phiếu khi có giá trị vị thế âm.";
  if (warning === "ssi_capture_storage_unavailable") return "Chưa lưu được bản đối soát cục bộ";
  return "Có cảnh báo đối soát từ SSI cần được kiểm tra";
}

function formatProviderWarnings(warnings: string[]): string {
  return Array.from(new Set(warnings.map(formatProviderWarning))).join(". ");
}

function formattedDifference(value: PortfolioValue | undefined): string {
  const amount = numericValue(value);
  if (amount == null) return "Chưa đủ dữ liệu để so sánh";
  return `${amount > 0 ? "+" : ""}${money.format(amount)}`;
}

function formatProviderField(value: number | string | null): string {
  const amount = numericValue(value ?? undefined);
  return amount == null ? String(value ?? "SSI chưa cung cấp") : money.format(amount);
}

function formattedTimestamp(value: string | null | undefined): string | null {
  if (!value) return null;
  const timestamp = new Date(value);
  return Number.isNaN(timestamp.getTime()) ? null : timestamp.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" });
}

function providerReceiptLabel(endpoint: string): string {
  const labels: Record<string, string> = {
    accountBalance: "Số dư",
    position: "Vị thế",
    ppmmrAccount: "Sức mua và margin",
  };
  return labels[endpoint] ?? "Phản hồi SSI";
}

function providerSource(snapshot: PortfolioSnapshot, field: string): string {
  return snapshot.field_provenance?.[field] ?? "SSI chưa ghi nhận đường dẫn nguồn";
}

function providerFieldLabel(field: string): string | undefined {
  const labels: Record<string, string> = {
    equity: "Equity theo SSI",
    equitySSI: "Equity SSI",
    ee: "EE theo SSI",
    eeCash: "EE Cash theo SSI",
    bankBalance: "Số dư ngân hàng",
    collateralAsset: "Tài sản bảo đảm",
    totalDebt: "Tổng nợ",
    debt: "Nợ",
    liability: "Nghĩa vụ tài chính",
    liabilitySSI: "Nghĩa vụ với SSI",
    fees: "Phí",
    interestSSI: "Lãi SSI",
    interestSPV: "Lãi SPV",
    marginRatio: "Tỷ lệ margin",
    marginRatioSSI: "Tỷ lệ margin SSI",
    loanValue: "Giá trị khoản vay",
    lmvNonMarginable: "LMV không margin",
    withdrawable: "Số được rút",
    accountBalance: "accountBalance theo PPMMR",
  };
  return labels[field];
}

function DerivativeFields({
  title,
  fields,
  available,
  sourcePrefix,
  provenance,
}: {
  title: string;
  fields: Record<string, PortfolioValue>;
  available: boolean;
  sourcePrefix: string;
  provenance: Record<string, string | null>;
}) {
  const entries = Object.entries(fields).filter(([, value]) => value != null);
  return (
    <details className="portfolio-derivative-details">
      <summary>{title} ({entries.length} trường có dữ liệu)</summary>
      {!available ? (
        <p className="muted">SSI không trả phần dữ liệu này trong lần đọc.</p>
      ) : entries.length === 0 ? (
        <p className="muted">SSI không trả trường có giá trị trong phần này.</p>
      ) : (
        <div className="table-wrap compact">
          <table>
            <thead><tr><th>Trường gốc</th><th>Giá trị gốc SSI</th><th>Nguồn</th></tr></thead>
            <tbody>
              {entries.map(([field, value]) => {
                const sourceKey = `${sourcePrefix}.${field}`;
                return (
                  <tr key={field}>
                    <td><code>{field}</code></td>
                    <td className="number"><strong>{String(value)}</strong></td>
                    <td><code>{provenance[sourceKey] ?? "Nguồn chưa ghi nhận"}</code></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </details>
  );
}

function DerivativePositions({
  title,
  positions,
  available,
  sourceKey,
  provenance,
}: {
  title: string;
  positions: NonNullable<PortfolioSnapshot["derivative"]>["open_positions"];
  available: boolean;
  sourceKey: string;
  provenance: Record<string, string | null>;
}) {
  return (
    <details className="portfolio-derivative-details">
      <summary>{title} ({positions.length} dòng SSI)</summary>
      {!available ? (
        <p className="muted">SSI không trả danh sách này trong lần đọc.</p>
      ) : positions.length === 0 ? (
        <p className="muted">SSI trả danh sách rỗng.</p>
      ) : (
        <div className="portfolio-derivative-position-list">
          {positions.map((position, index) => {
            const base = `${sourceKey}[${index}]`;
            const fields = Object.entries(position).filter(([, value]) => value != null);
            return (
              <article className="portfolio-derivative-position" key={`${position.symbol ?? "position"}-${index}`}>
                <strong>{position.symbol ?? "SSI chưa cung cấp mã"}</strong>
                <div className="portfolio-derivative-raw-grid">
                  {fields.map(([field, value]) => (
                    <div key={field}>
                      <code>{field}</code>
                      <strong>{String(value)}</strong>
                      <small><code>{provenance[`${base}.${field}`] ?? "Nguồn chưa ghi nhận"}</code></small>
                    </div>
                  ))}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </details>
  );
}

export function PortfolioPage() {
  const auth = useAuth();
  const queryClient = useQueryClient();
  const [sampleCase, setSampleCase] = useState<SampleCase | null>(null);
  const [privateSessionError, setPrivateSessionError] = useState("");
  const [browserActor, setBrowserActor] = useState(rememberedPrivateActor);
  const identityQuery = useQuery({
    queryKey: ["portfolio-private-session"],
    queryFn: () => ensurePrivateSession(true),
    staleTime: 0,
    refetchOnWindowFocus: "always",
    retry: false,
  });
  const actorId = identityQuery.data?.actor_id === browserActor ? browserActor : "";
  const [sessionId, setSessionId] = useState(() =>
    typeof window === "undefined" ? "" : sessionStorage.getItem("ssiTradingSessionId") ?? "",
  );
  const [accountNo, setAccountNo] = useState("");
  const restored = useQuery({
    queryKey: ["portfolio-trading-session", actorId],
    queryFn: ({ signal }) => restoreTradingSession(signal),
    enabled: auth.enabled === true && Boolean(actorId),
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
  const restoringSession = auth.enabled === true && restored.isPending;
  useEffect(() => {
    if (!auth.enabled || restored.isPending) return;
    setSessionId(restored.data?.session_id ?? "");
  }, [auth.enabled, restored.data, restored.isPending]);
  useEffect(() => {
    function syncPrivateSession() {
      const nextActor = rememberedPrivateActor();
      const cachedActor = queryClient.getQueryData<PrivateSession>(["portfolio-private-session"])?.actor_id;
      setBrowserActor(nextActor);
      setSessionId(sessionStorage.getItem("ssiTradingSessionId") ?? "");
      setAccountNo("");
      if (cachedActor && cachedActor !== nextActor) {
        setSampleCase(null);
        queryClient.removeQueries({ predicate: (item) => ["portfolio-overview", "portfolio-analysis", "ssi-accounts"].includes(String(item.queryKey[0])) });
        void queryClient.invalidateQueries({ queryKey: ["portfolio-private-session"] });
      }
    }
    window.addEventListener(privateSessionEvent, syncPrivateSession);
    return () => window.removeEventListener(privateSessionEvent, syncPrivateSession);
  }, [queryClient]);
  const accountsQuery = useQuery({
    queryKey: ["ssi-accounts", actorId, sessionId.trim()],
    queryFn: () => marketApi.ssiAccounts(sessionId.trim()),
    enabled: Boolean(actorId) && sessionId.trim().length > 0 && !sampleCase,
    retry: false,
  });

  const hasSsiSelection = !sampleCase && sessionId.trim().length > 0;
  const accountNoIsKnown = !accountsQuery.data?.length || accountsQuery.data.some(
    (item) => item.account_no === accountNo.trim(),
  );
  const canReadSsi = Boolean(actorId) && hasSsiSelection && Boolean(accountNo.trim()) && accountNoIsKnown;
  const importMutation = useMutation({
    mutationFn: () => marketApi.importSsiPortfolio(sessionId.trim(), accountNo.trim()),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["portfolio-overview"] });
    },
  });
  const query = useQuery({
    queryKey: ["portfolio-overview", actorId],
    queryFn: marketApi.portfolio,
    enabled: Boolean(actorId) && !hasSsiSelection && !sampleCase && !restoringSession && !restored.isError,
    retry: false,
  });
  const hasSavedSelection = !sampleCase && !hasSsiSelection && Boolean(query.data && query.data.provider !== "fixture");
  const analysisSource: PortfolioAnalysisSource = sampleCase
    ? { source: "sample", sample_case: sampleCase }
    : hasSsiSelection
      ? { source: "live", session_id: sessionId.trim(), account_no: accountNo.trim() }
      : { source: "saved", account_no: query.data?.account, as_of: query.data?.snapshot.as_of };
  const analysisKey = ["portfolio-analysis", actorId, analysisSource];
  const analysisQuery = useQuery({
    queryKey: analysisKey,
    queryFn: ({ signal }) => portfolioAnalysisApi.analyze(analysisSource, {}, signal),
    enabled: Boolean(actorId) && (Boolean(sampleCase) || canReadSsi || hasSavedSelection),
    structuralSharing: false,
    retry: false,
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: "always",
  });
  const liveQuery = { ...analysisQuery, data: hasSsiSelection ? analysisQuery.data?.overview : undefined };

  async function closePrivateSession() {
    await endPrivateSession();
    setSessionId("");
    setAccountNo("");
    setSampleCase(null);
    queryClient.removeQueries({ predicate: (item) => ["portfolio-overview", "portfolio-analysis", "ssi-accounts"].includes(String(item.queryKey[0])) });
    await identityQuery.refetch();
  }

  if (identityQuery.isError) return <main className="page-shell portfolio-page"><section className="state-panel"><h1>Danh mục</h1><p role="alert">Chưa mở được phiên riêng cho Danh mục.</p><button type="button" onClick={() => void identityQuery.refetch()}>Thử lại</button></section></main>;
  if (!sampleCase && auth.enabled && restored.isError) return <main className="page-shell portfolio-page"><section className="state-panel"><h1>Danh mục</h1><p role="alert">Chưa kiểm tra được kết nối SSI đã lưu. Vui lòng thử lại.</p><button type="button" onClick={() => void restored.refetch()}>Thử lại</button><Link to="/connections">Quản lý kết nối SSI</Link></section></main>;
  if (!sampleCase && restoringSession) return <main className="page-shell portfolio-page"><p className="muted" role="status">Đang kiểm tra kết nối SSI đã lưu…</p></main>;
  if (identityQuery.isPending || !actorId || sampleCase && analysisQuery.isPending) return <main className="page-shell portfolio-page"><p className="muted" role="status">Đang mở danh mục…</p></main>;
  if (sampleCase && analysisQuery.isError) return <main className="page-shell portfolio-page"><section className="state-panel"><h1>Danh mục mẫu</h1><p role="alert">{analysisQuery.error.message}</p><button type="button" onClick={() => void analysisQuery.refetch()}>Thử lại</button><button type="button" className="secondary-button" onClick={() => setSampleCase(null)}>Quay lại</button></section></main>;

  if (!sampleCase && !hasSsiSelection && query.isLoading) {
    return (
      <main className="page-shell portfolio-page concept-page concept-portfolio-page">
        <PortfolioHeading />
        <p className="muted portfolio-loading-note" aria-live="polite">
          Đang tải danh mục đầu tư...
        </p>
      </main>
    );
  }

  if (!sampleCase && !hasSsiSelection && query.data?.provider === "fixture") {
    return (
      <main className="page-shell portfolio-page concept-page concept-portfolio-page">
        <PortfolioHeading />
        <section className="state-panel state-loading" aria-labelledby="portfolio-empty-title">
          <div className="state-mark"><ShieldCheck size={22} /></div>
          <div>
            <p className="state-label">Portfolio / chờ nguồn dữ liệu</p>
            <h2 id="portfolio-empty-title">Danh mục thật đang chờ phiên SSI</h2>
            <p className="muted">Xác thực OTP một lần để đọc số dư, vị thế và tỷ trọng từ SSI Trading ở chế độ chỉ xem.</p>
            <div className="portfolio-entry-actions"><Link className="secondary-button" to="/connections">
              Mở Kết nối SSI <ArrowRight size={14} />
            </Link>
            <button type="button" onClick={() => setSampleCase("complete")}>Thử với dữ liệu mẫu</button></div>
          </div>
        </section>
      </main>
    );
  }

  function submitImport(event: FormEvent) {
    event.preventDefault();
    if (canReadSsi) importMutation.mutate();
  }

  function changeAccount(nextAccount: string) {
    if (nextAccount === accountNo) return;
    importMutation.reset();
    setAccountNo(nextAccount);
  }

  // A live session never falls through to the cached fixture or to a result
  // for another account. Keep account selection available even before the
  // first successful read.
  if (hasSsiSelection && !liveQuery.data) {
    return (
      <main className="page-shell portfolio-page concept-page concept-portfolio-page">
        <div className="page-heading">
          <div>
            <h1>Danh mục Đầu tư</h1>
            <p className="muted">Chọn tiểu khoản cần xem. Kết quả chỉ hiển thị sau khi SSI trả dữ liệu cho lựa chọn này.</p>
          </div>
          <span className="status-pill"><span className="status-dot" />SSI Trading · chỉ xem</span>
        </div>
        <form className="panel import-form" onSubmit={submitImport}>
          <div className="panel-heading">
            <h2><RefreshCw size={18} color="var(--brand)" /> Kết nối tiểu khoản SSI</h2>
            <span className="brand-tagline">Chỉ xem, không gửi lệnh</span>
          </div>
          <div className="import-fields">
            <AccountSelector
              accountNo={accountNo}
              accounts={accountsQuery.data}
              discoveryPending={accountsQuery.isPending}
              onChange={changeAccount}
            />
            {liveQuery.isError && (
              <button className="secondary-button" type="button" disabled={!canReadSsi || liveQuery.isFetching} onClick={() => void liveQuery.refetch()}>
                {liveQuery.isFetching ? "Đang đọc SSI…" : "Thử đọc lại"}
              </button>
            )}
            <button type="submit" disabled={importMutation.isPending || !canReadSsi}>
              <Save size={15} />
              <span>{importMutation.isPending ? "Đang lưu snapshot…" : "Lưu snapshot"}</span>
            </button>
          </div>
          {!accountNo.trim() && !accountsQuery.isPending && (
            <div className="notice">Vui lòng chọn hoặc nhập tiểu khoản SSI.</div>
          )}
          {accountsQuery.isError && (
            <div className="notice warning"><AlertCircle size={16} /><span>Không nhận diện được tiểu khoản; nhập Account No SSI để tiếp tục.</span></div>
          )}
          {canReadSsi && liveQuery.isPending && (
            <div className="notice">Đang đọc dữ liệu trực tiếp từ SSI…</div>
          )}
          {liveQuery.isError && (
            <div className="error-banner">SSI chưa trả được dữ liệu cho lựa chọn này. Kiểm tra phiên và tiểu khoản, rồi thử lại.</div>
          )}
          {importMutation.isError && (
            <div className="error-banner">Không thể lưu snapshot từ tiểu khoản SSI đã chọn.</div>
          )}
          {importMutation.isSuccess && (
            <div className="notice"><ShieldCheck size={16} /><span>Đã lưu snapshot ({importMutation.data.holdings_seen} vị thế).</span></div>
          )}
        </form>
      </main>
    );
  }

  if (!sampleCase && !hasSsiSelection && query.isError) {
    return (
      <main className="page-shell portfolio-page concept-page concept-portfolio-page">
        <PortfolioHeading />
        <section className="state-panel state-loading" aria-labelledby="portfolio-account-required-title">
          <div className="state-mark"><AlertCircle size={22} /></div>
          <div>
            <p className="state-label">Portfolio / cần chọn tài khoản</p>
            <h2 id="portfolio-account-required-title">Chọn tiểu khoản SSI để xem danh mục</h2>
            <p className="muted">Không tải được danh mục mặc định khi chưa chọn tiểu khoản. Kết nối SSI, xác thực OTP và chọn đúng tiểu khoản để tránh xem nhầm số liệu giữa các tài khoản.</p>
            <Link className="secondary-button" to="/connections">
              Mở Kết nối SSI <ArrowRight size={14} />
            </Link>
            <button type="button" className="secondary-button" onClick={() => setSampleCase("complete")}>Thử với dữ liệu mẫu</button>
          </div>
        </section>
      </main>
    );
  }

  const overview = sampleCase ? analysisQuery.data?.overview : hasSsiSelection ? liveQuery.data : analysisQuery.data?.overview ?? query.data;
  const snapshot: PortfolioSnapshot | undefined = overview?.snapshot;
  if (!snapshot || !overview) {
    return (
      <main className="page-shell portfolio-page concept-page concept-portfolio-page">
        <PortfolioHeading />
        <p className="muted portfolio-loading-note" aria-live="polite">Đang tải dữ liệu danh mục…</p>
      </main>
    );
  }
  const account = overview.account;
  const provider = overview.provider;
  const requestedAccount = (overview.requested_account ?? accountNo).trim();
  const resolvedAccount = (overview.resolved_account ?? account).trim();
  const accountMismatch = !sampleCase && Boolean(accountNo.trim() && (
    requestedAccount !== accountNo.trim() || resolvedAccount !== accountNo.trim() || account.trim() !== accountNo.trim()
  ));
  const isDerivative = overview.data_state === "derivative_account"
    || overview.account_type?.toLowerCase() === "derivative";
  if (accountMismatch) {
    return (
      <main className="page-shell portfolio-page concept-page concept-portfolio-page">
        <div className="page-heading">
          <div><h1>Danh mục Đầu tư</h1><p className="muted">Phản hồi SSI không xác nhận đúng tiểu khoản đã chọn.</p></div>
          <span className="status-pill"><span className="status-dot" />SSI Trading · chỉ xem</span>
        </div>
        <div className="error-banner" role="alert"><AlertCircle size={16} /><span>Đã ẩn dữ liệu vì danh tính tiểu khoản trong phản hồi không khớp lựa chọn hiện tại. Chọn lại hoặc tải lại dữ liệu.</span></div>
        <div className="import-fields" style={{ marginTop: 16 }}>
          <AccountSelector accountNo={accountNo} accounts={accountsQuery.data} discoveryPending={accountsQuery.isPending} onChange={changeAccount} />
          <button type="button" className="secondary-button" disabled={!canReadSsi || liveQuery.isFetching} onClick={() => void liveQuery.refetch()}>
            {liveQuery.isFetching ? "Đang đọc SSI…" : "Đọc lại tiểu khoản đã chọn"}
          </button>
        </div>
      </main>
    );
  }

  if (isDerivative) {
    const derivative = snapshot.derivative;
    const provenance = derivative?.field_provenance ?? {};
    const receiptTimes = Object.entries(snapshot.provider_received_at ?? {})
      .map(([endpoint, value]) => ({ endpoint, formatted: formattedTimestamp(value) }))
      .filter((item): item is { endpoint: string; formatted: string } => Boolean(item.formatted));
    const limitations = derivative?.valuation_limitations ?? [];
    return (
      <main className="page-shell portfolio-page concept-page concept-portfolio-page">
        <div className="page-heading">
          <div>
            <h1>Tài khoản phái sinh SSI</h1>
            <p className="muted">
              Tiểu khoản <strong>{account}</strong> · đọc dữ liệu lúc {formattedTimestamp(snapshot.collected_at ?? snapshot.as_of) ?? "SSI chưa ghi nhận"}
            </p>
            {receiptTimes.length > 0 && (
              <p className="muted portfolio-receipt-times">
                SSI phản hồi: {receiptTimes.map(({ endpoint, formatted }) => `${providerReceiptLabel(endpoint)} lúc ${formatted}`).join(" · ")}
              </p>
            )}
          </div>
          <span className="status-pill"><span className="status-dot" />SSI Trading · chỉ xem</span>
        </div>
        <div className="read-only-strip"><ShieldCheck size={16} /> Đây là dữ liệu phái sinh SSI. Trang không quy đổi thành tài sản cổ phiếu hoặc gửi lệnh.</div>
        <section className="panel portfolio-derivative-panel">
          <div className="notice warning" role="note">
            <AlertCircle size={16} />
            <span>
              Chưa tính giá trị danh mục, tỷ trọng hay lãi/lỗ phái sinh: chưa xác minh hệ số hợp đồng và giá đánh dấu.
              {limitations.length > 0 ? ` Giới hạn nguồn: ${limitations.map((item) => item === "contract_multiplier_and_mark_price_not_verified" ? "chưa xác minh hệ số hợp đồng và mark price" : "cơ sở định giá chưa xác minh").join("; ")}.` : ""}
            </span>
          </div>
          <p className="muted">
            SSI báo {derivative?.open_positions.length ?? 0} dòng vị thế mở và {derivative?.close_positions.length ?? 0} dòng vị thế đóng.
            {derivative?.position_scope === "provider_summary" ? " Đây là phạm vi tóm tắt do SSI trả về." : ""}
          </p>
          <p className="muted">Chức năng lưu snapshot cho tài khoản phái sinh chưa được hỗ trợ.</p>
          {derivative ? (
            <div className="portfolio-derivative-details-list">
              <DerivativeFields title="Số dư SSI (giữ nguyên trường gốc)" fields={derivative.balance} available={derivative.balance_available} sourcePrefix="accountBalance.derivative" provenance={provenance} />
              <DerivativeFields title="Trường PPMMR SSI (giữ nguyên trường gốc)" fields={derivative.ppmmr} available={derivative.ppmmr_available} sourcePrefix="ppmmrAccount.derivative" provenance={provenance} />
              <DerivativePositions title="Vị thế mở theo SSI" positions={derivative.open_positions} available={derivative.positions_available} sourceKey="position.derivative.derOpenPositions" provenance={provenance} />
              <DerivativePositions title="Vị thế đóng theo SSI" positions={derivative.close_positions} available={derivative.positions_available} sourceKey="position.derivative.derClosePositions" provenance={provenance} />
            </div>
          ) : <p className="muted">SSI chưa cung cấp cấu trúc dữ liệu phái sinh đã xác minh.</p>}
        </section>
        <form className="panel import-form" onSubmit={(event) => event.preventDefault()}>
          <div className="panel-heading"><h2><RefreshCw size={18} color="var(--brand)" /> Đọc dữ liệu SSI</h2><span className="brand-tagline">Chỉ xem</span></div>
          <div className="import-fields">
            <AccountSelector accountNo={accountNo} accounts={accountsQuery.data} discoveryPending={accountsQuery.isPending} onChange={changeAccount} />
            <button type="button" className="secondary-button" disabled={!canReadSsi || liveQuery.isFetching} onClick={() => void liveQuery.refetch()}>
              {liveQuery.isFetching ? "Đang đọc SSI…" : "Làm mới dữ liệu SSI"}
            </button>
          </div>
          {liveQuery.isError && <div className="error-banner">SSI chưa thể làm mới dữ liệu. Kiểm tra phiên và tiểu khoản, rồi thử lại.</div>}
        </form>
        <p className="notice" style={{ marginTop: 20 }}>
          <ShieldCheck size={16} />
          <span>{overview.warnings.length > 0 ? formatProviderWarnings(overview.warnings) : "Không có cảnh báo từ snapshot SSI."}</span>
        </p>
      </main>
    );
  }

  const summary = portfolioSummary(snapshot);
  const coverage = summary.coverage;
  const stockWeightBasisVerified = snapshot.weight_basis === "priced_equity_positions";
  const pnlValue = numericValue(summary.unrealizedPnl);
  const isPnlPositive = pnlValue != null && pnlValue >= 0;
  const reportedMarketValue = snapshot.reported_market_value;
  const pricedMarketValue = snapshot.priced_market_value;
  const equityDifference = snapshot.reconciliation?.calculated_minus_reported_total_equity;
  const marketValueDifference = snapshot.reconciliation?.calculated_minus_reported_market_value;
  const ppmmrEntries = Object.entries(snapshot.ppmmr ?? {});
  const ppmmrProvidedEntries = ppmmrEntries.filter(([field, value]) => value != null && ![
    "accountNo", "purchasingPower", "totalEquity", "totalAssets", "lmv",
  ].includes(field));
  const ppmmrProvidedCount = ppmmrProvidedEntries.length;
  const accountBalanceFields: Array<[string, string, number | string | null | undefined]> = [
    ["accountBalance", "Số dư accountBalance", snapshot.cash],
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
  const accountBalanceProvidedCount = accountBalanceFields.filter(([field, , value]) => field !== "accountBalance" && value != null).length;
  const accountBalanceProvenanceKeys: Record<string, string> = {
    totalDebt: "total_debt", onHoldCash: "on_hold_cash", sellUnmatched: "sell_unmatched",
    buyUnmatched: "buy_unmatched", interestLoan: "interest_loan", overdueFeeLoan: "overdue_fee_loan",
    sellT0: "sell_t0", sellT1: "sell_t1", sellT2: "sell_t2", buyT0: "buy_t0", buyT1: "buy_t1", buyT2: "buy_t2",
    advancedCashT0: "advanced_cash_t0", advancedCashT1: "advanced_cash_t1", holdSubscription: "hold_subscription",
  };
  const holdingReportedValues = snapshot.holdings.filter((holding) => holding.provider_market_value != null);
  const receiptTimes = Object.entries(snapshot.provider_received_at ?? {})
    .map(([endpoint, value]) => ({ endpoint, formatted: formattedTimestamp(value) }))
    .filter((item): item is { endpoint: string; formatted: string } => Boolean(item.formatted));
  const collectedAt = formattedTimestamp(snapshot.collected_at ?? snapshot.as_of);

  return (
    <main className="page-shell portfolio-page concept-page concept-portfolio-page">
      {sampleCase && <div className="portfolio-mode-bar">
        <label><strong>Dữ liệu mẫu</strong><select aria-label="Tình huống dữ liệu mẫu" value={sampleCase} onChange={(event) => setSampleCase(event.target.value as SampleCase)}>
          <option value="complete">Đủ dữ liệu</option><option value="missing_price">Thiếu giá FPT</option><option value="missing_cost">Thiếu giá vốn FPT</option><option value="empty">Danh mục rỗng</option><option value="negative_cash">Số dư tiền âm</option>
        </select></label>
        <button type="button" className="secondary-button" onClick={() => setSampleCase(null)}>Quay lại danh mục SSI</button>
      </div>}
      <header className="concept-page-heading portfolio-heading">
        <div>
          <p className="concept-eyebrow">{sampleCase ? "Dữ liệu mẫu" : `${overview.account_type || "Loại tiểu khoản chưa ghi nhận"} · SSI Trading`}</p>
          <h1>Danh mục</h1>
          <p className="concept-page-subtitle">
            Tiểu khoản <strong>{account || accountNo}</strong> · dữ liệu đọc lúc {collectedAt ?? "SSI chưa ghi nhận"}
          </p>
          {receiptTimes.length > 0 && (
            <p className="muted portfolio-receipt-times">
              SSI phản hồi: {receiptTimes.map(({ endpoint, formatted }) => `${providerReceiptLabel(endpoint)} lúc ${formatted}`).join(" · ")}
            </p>
          )}
        </div>
        <span className="status-pill">
          <span className="status-dot" />
          {provider === "fixture" || provider === "sample"
            ? "Dữ liệu mẫu"
            : "SSI Trading (Read-only)"}
        </span>
        {auth.enabled ? <Link className="secondary-button" to="/connections">Quản lý kết nối SSI</Link>
          : <button type="button" className="secondary-button" onClick={() => { setPrivateSessionError(""); void closePrivateSession().catch((error: unknown) => setPrivateSessionError(error instanceof Error ? error.message : "Chưa kết thúc được phiên.")); }}>Kết thúc phiên riêng</button>}
      </header>

      {privateSessionError && <p className="error-banner" role="alert">{privateSessionError}</p>}
      <div className="read-only-strip"><ShieldCheck size={16} /> Dữ liệu snapshot, chỉ xem. Astro Fi không gửi lệnh giao dịch.</div>
      {provider !== "fixture" && provider !== "sample" && (
        <div className="notice warning portfolio-units-note" role="note">
          <AlertCircle size={16} />
          <span>Giữ nguyên đơn vị số SSI trả về, chưa quy đổi. Giá trị và lãi/lỗ ước tính giả định khối lượng là cổ phiếu và giá thị trường cùng đơn vị với giá vốn; chưa có xác nhận quy ước đơn vị cho các trường này.</span>
        </div>
      )}

      {(sampleCase || hasSsiSelection || hasSavedSelection) && <PortfolioAnalysisPanel
        key={JSON.stringify([actorId, analysisSource])}
        source={analysisSource}
        initialResult={analysisQuery.data}
        onResult={(result) => queryClient.setQueryData(analysisKey, result)}
        loading={analysisQuery.isFetching}
        loadError={analysisQuery.error}
        onRetry={() => void analysisQuery.refetch()}
      />}

      <div className="market-overview portfolio-metrics">
        <div className="overview-card overview-primary">
          <span>
            <Wallet size={15} /> {summary.equity.source === "calculated" ? "Equity ròng tự tính (ước tính)" : summary.equity.source === "ssi" ? "TotalEquity SSI" : "Equity chưa có nguồn"}
          </span>
          <strong title={rawValueTitle(summary.equity.value)}>{summary.equity.value == null && summary.equity.source === "ssi" ? "SSI chưa cung cấp" : formattedMoney(summary.equity.value)}</strong>
          <em>{summary.equity.source === "calculated" ? "Ước tính từ dữ liệu đầy đủ; không phải số SSI báo cáo" : summary.equity.source === "ssi" ? `Trường TotalEquity SSI · ${providerSource(snapshot, "total_equity")}` : "SSI chưa cung cấp TotalEquity; chưa đủ dữ liệu tính equity ròng"}</em>
        </div>

        <div className="overview-card">
          <span>
            <Banknote size={15} /> {sampleCase ? "Số dư tiền mẫu" : "Số dư tiền SSI"}
          </span>
          <strong title={rawValueTitle(snapshot.cash)}>{formattedProviderMoney(snapshot.cash)}</strong>
          <em>AccountBalance endpoint · {providerSource(snapshot, "cash")}; khác số được rút và sức mua</em>
        </div>

        <div className="overview-card">
          <span><Banknote size={15} /> Sức mua SSI</span>
          <strong title={rawValueTitle(summary.purchasingPower)}>{formattedProviderMoney(summary.purchasingPower)}</strong>
          <em>Số SSI trả riêng; buy T0 không thay thế sức mua</em>
        </div>

        <div className="overview-card">
          <span>
            {pnlValue == null ? <AlertCircle size={15} /> : isPnlPositive ? <TrendingUp size={15} /> : <TrendingDown size={15} />} Lãi/lỗ chưa thực hiện (ước tính)
          </span>
          <strong title={rawValueTitle(summary.unrealizedPnl)} className={summary.pnlComplete ? (isPnlPositive ? "positive" : "negative") : ""}>
            {coverage.total === 0
              ? "Không có vị thế"
              : summary.pnlComplete && pnlValue != null
                ? `${isPnlPositive ? "+" : ""}${money.format(pnlValue)}`
                : `Chưa đủ giá/vốn (${coverage.costed}/${coverage.total} mã)`}
          </strong>
          <em>Ước tính trên giá và giá vốn có đủ; không gồm lãi đã thực hiện</em>
        </div>
      </div>

      <div className="portfolio-coverage-strip">
        <strong>Vị thế đủ dữ liệu ước tính giá trị: {coverage.valuationReady}/{coverage.total}</strong>
        {coverage.zeroQuantity > 0 && (
          <span>Giá có sẵn cho {coverage.quoted}/{coverage.total} mã · {coverage.zeroQuantity} vị thế khối lượng 0 không cần giá</span>
        )}
        {!summary.valuationComplete && coverage.total > 0 && (
          <span title={rawValueTitle(pricedMarketValue)}>{numericValue(pricedMarketValue) == null ? "Chưa có phần vị thế đủ dữ liệu để định giá · tổng còn thiếu dữ liệu" : `Phần đã định giá (ước tính): ${formattedMoney(pricedMarketValue)} · tổng còn thiếu dữ liệu`}</span>
        )}
      </div>

      {hasSsiSelection && (
        <section className="panel portfolio-reconciliation">
          <div className="panel-heading">
            <h2><Layers size={18} color="var(--brand)" /> Đối chiếu số SSI và giá trị ước tính</h2>
            <span className="muted">Giữ riêng số SSI báo cáo và phép tính từ giá có nguồn</span>
          </div>
          <p className="muted portfolio-reconciliation-note">
            Giá cổ phiếu có thể thuộc phiên hoặc thời điểm khác với số dư SSI. Số hiển thị được định dạng để dễ đọc; phép tính đối soát giữ độ chính xác đầy đủ từ dữ liệu nguồn. Chênh lệch được giữ nguyên để đối chiếu, không tự điều chỉnh.
          </p>
          <div className="portfolio-reconciliation-grid">
            <div><span>LMV SSI báo cáo <small>{providerSource(snapshot, "reported_market_value")}</small></span><strong title={rawValueTitle(reportedMarketValue)}>{formattedProviderMoney(reportedMarketValue)}</strong></div>
            <div><span>Giá trị toàn bộ vị thế theo giá (ước tính)</span><strong title={rawValueTitle(snapshot.market_value)}>{summary.valuationComplete ? formattedMoney(snapshot.market_value) : "Chưa đủ dữ liệu để tính tổng"}</strong></div>
            <div><span>Chênh lệch giá trị ước tính − LMV SSI</span><strong title={rawValueTitle(marketValueDifference)}>{formattedDifference(marketValueDifference)}</strong></div>
            <div><span>TotalEquity SSI <small>{providerSource(snapshot, "total_equity")}</small></span><strong title={rawValueTitle(snapshot.total_equity)}>{formattedProviderMoney(snapshot.total_equity)}</strong></div>
            <div><span>Equity ròng tự tính (ước tính)</span><strong title={rawValueTitle(snapshot.calculated_net_value)}>{formattedMoney(snapshot.calculated_net_value)}</strong></div>
            <div><span>Chênh lệch equity ước tính − SSI</span><strong title={rawValueTitle(equityDifference)}>{formattedDifference(equityDifference)}</strong></div>
            <div><span>Tổng tài sản SSI <small>{providerSource(snapshot, "total_assets")}</small></span><strong title={rawValueTitle(snapshot.total_assets)}>{formattedProviderMoney(snapshot.total_assets)}</strong></div>
            {snapshot.investment_asset != null && (
              <div><span>Tài sản đầu tư tách riêng theo SSI</span><strong title={rawValueTitle(snapshot.investment_asset)}>{formattedProviderMoney(snapshot.investment_asset)}</strong></div>
            )}
          </div>
          <details style={{ marginTop: 16 }}>
            <summary>Chi tiết số dư ({accountBalanceProvidedCount} trường có dữ liệu)</summary>
            {accountBalanceProvidedCount > 0 ? (
              <div className="table-wrap compact" style={{ marginTop: 8 }}>
                <table>
                  <thead><tr><th>Trường SSI</th><th>Ý nghĩa</th><th className="number">Giá trị</th><th>Nguồn</th></tr></thead>
                  <tbody>
                    {accountBalanceFields.filter(([field, , value]) => field !== "accountBalance" && value != null).map(([field, label, value]) => (
                      <tr key={field}>
                        <td><code>{field}</code></td><td>{label}</td><td className="number" title={rawValueTitle(value)}>{formattedProviderMoney(value)}</td>
                        <td><code>{providerSource(snapshot, accountBalanceProvenanceKeys[field] ?? field)}</code></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="muted">SSI chưa trả các trường số dư bổ sung.</p>}
          </details>
          {overview.provider_fields?.ppmmr === false && (
            <div className="notice warning" style={{ marginTop: 12 }}>
              <AlertCircle size={16} /><span>SSI không trả các trường sức mua và margin nâng cao cho tiểu khoản này.</span>
            </div>
          )}
          {ppmmrProvidedCount > 0 && (
            <details style={{ marginTop: 12 }}>
              <summary>Trường sức mua và margin SSI có dữ liệu ({ppmmrProvidedCount})</summary>
              <div className="table-wrap compact" style={{ marginTop: 8 }}>
                <table>
                  <thead><tr><th>Trường SSI</th><th>Ý nghĩa nếu đã xác nhận</th><th className="number">Giá trị gốc SSI</th><th>Nguồn</th></tr></thead>
                  <tbody>
                    {ppmmrProvidedEntries.map(([field, value]) => (
                      <tr key={field}>
                        <td><code>{field}</code></td>
                        <td>{providerFieldLabel(field) ?? "—"}</td>
                        <td className="number" title={rawValueTitle(value)}>{formatProviderField(value)}</td>
                        <td><code>ppmmrAccount.{field}</code></td>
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
      {!sampleCase && <form className="panel import-form" onSubmit={submitImport}>
        <div className="panel-heading">
          <h2>
            <RefreshCw size={18} color="var(--brand)" /> Đồng bộ dữ liệu từ SSI Trading
          </h2>
          <span className="brand-tagline">Token lưu trữ an toàn Server-side</span>
        </div>

        <div className="import-fields">
          <div className="session-state">
            <label>Trạng thái phiên</label>
            {sessionId ? (
              <span className="connected">
                <ShieldCheck size={16} /> Phiên SSI Trading đã xác thực
              </span>
            ) : (
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <span className="muted">
                  Chưa xác thực OTP.
                </span>
                <Link
                  className="ticker-link"
                  to="/connections"
                  style={{ padding: "3px 8px" }}
                >
                  Kết nối SSI →
                </Link>
              </div>
            )}
          </div>

          <AccountSelector
            accountNo={accountNo}
            accounts={accountsQuery.data}
            discoveryPending={accountsQuery.isPending}
            onChange={changeAccount}
          />

          <button
            type="button"
            className="secondary-button"
            disabled={!canReadSsi || liveQuery.isFetching}
            onClick={() => void liveQuery.refetch()}
          >
            {liveQuery.isFetching ? "Đang đọc SSI…" : "Làm mới dữ liệu SSI"}
          </button>

          <button
            type="submit"
            disabled={importMutation.isPending || !canReadSsi}
          >
            <Save size={15} />
            <span>{importMutation.isPending ? "Đang đồng bộ..." : "Lưu snapshot"}</span>
          </button>
        </div>

        {accountsQuery.isError && (
          <div className="notice warning">
            <AlertCircle size={16} />
            <span>Chưa nhận diện được tiểu khoản SSI; bạn có thể nhập Account No thủ công.</span>
          </div>
        )}
        {!accountNo.trim() && !accountsQuery.isPending && (
          <div className="notice">Vui lòng chọn tiểu khoản trước khi đồng bộ.</div>
        )}
        {importMutation.isError && (
          <div className="error-banner">
            <AlertCircle size={16} />
            <span>{importMutation.error instanceof Error ? importMutation.error.message : "Không thể lưu snapshot"}</span>
          </div>
        )}
        {importMutation.isSuccess && (
          <div className="notice">
            <ShieldCheck size={16} />
            <span>Đã ghi nhận snapshot mới từ SSI ({importMutation.data.holdings_seen} vị thế).</span>
          </div>
        )}
        {liveQuery.isFetching && (
          <div className="notice">Đang cập nhật dữ liệu của tiểu khoản {account}…</div>
        )}
        {liveQuery.isError && (
          <div className="error-banner">
            <AlertCircle size={16} />
            <span>SSI chưa thể làm mới dữ liệu. Snapshot trước vẫn thuộc tiểu khoản đang chọn; thử lại sau khi kiểm tra kết nối.</span>
          </div>
        )}
        {liveQuery.data && (
          <div className="notice">
            <ShieldCheck size={16} />
            <span>Đang hiển thị dữ liệu live của {account}; việc đọc này chưa ghi snapshot vào database.</span>
          </div>
        )}
        {liveQuery.data && snapshot.holdings.length === 0 && (
          <div className="notice warning">
            <AlertCircle size={16} />
            <span>Tài khoản hiện không có cổ phiếu. Dữ liệu số dư vẫn được lấy trực tiếp từ SSI.</span>
          </div>
        )}
      </form>}

      {/* Phân bổ danh mục */}
      <section className="allocation-plane" style={{ marginBottom: 32 }}>
        <div className="panel-heading">
          <h2>
            <PieChart size={18} color="var(--brand)" /> Tỷ trọng cổ phiếu (ước tính)
          </h2>
          <span className="muted">
            Độ tập trung cổ phiếu HHI (ước tính): <strong>{!summary.valuationComplete || !stockWeightBasisVerified || numericValue(snapshot.hhi) == null ? "Chưa đủ dữ liệu" : (numericValue(snapshot.hhi)! * 10000).toFixed(0)}</strong>{!summary.valuationComplete || !stockWeightBasisVerified || numericValue(snapshot.hhi) == null ? "" : " / 10.000"}
          </span>
        </div>
          <p className="muted">Tỷ trọng và HHI ước tính chỉ xét giá trị các vị thế cổ phiếu; chúng không cộng tiền mặt hay sức mua. {stockWeightBasisVerified ? "Cơ sở: tổng giá trị các vị thế đã định giá." : "Chưa có xác nhận về mẫu số tỷ trọng cổ phiếu."}</p>
        <div className="allocation-list">
          {snapshot.holdings.length === 0 && (
            <p className="muted">Không có tỷ trọng để phân bổ vì tài khoản hiện không có cổ phiếu.</p>
          )}
          {snapshot.holdings.map((holding, index) => {
            const weight = summary.valuationComplete && stockWeightBasisVerified ? numericValue(holding.weight) : null;
            return (
              <div className="allocation-row" key={`${holding.ticker}-${index}`}>
                <div className="allocation-label">
                  <strong>{holding.ticker}</strong>
                  <span>{weight == null ? "—" : `${(weight * 100).toFixed(1)}%`}</span>
                </div>
                <div className="allocation-track">
                  <i style={{ width: `${weight == null ? 0 : Math.min(100, weight * 100)}%` }} />
                </div>
                <div className="allocation-value" title={rawValueTitle(holding.market_value)}>{formattedMoney(holding.market_value)}</div>
              </div>
            );
          })}
        </div>
      </section>

      <section className="holdings-plane">
        <div className="panel-heading">
          <h2><Layers size={18} color="var(--brand)" /> Vị thế đang nắm giữ</h2>
          <span className="muted">
            {snapshot.holdings.length} mã · {sampleCase ? "dữ liệu mẫu" : "số liệu từ snapshot SSI"}
          </span>
        </div>
        <div className="table-wrap compact">
          <table>
            <thead>
              <tr>
                <th>Mã CK</th>
                <th className="number">Khối lượng</th>
                <th className="number">Bán được</th>
                <th className="number">Giá vốn TB</th>
                <th className="number">Giá và nguồn</th>
                <th className="number">Giá trị theo giá (ước tính)</th>
                <th className="number">Lãi/lỗ chưa thực hiện (ước tính)</th>
                <th className="number">Tỷ trọng</th>
              </tr>
            </thead>
            <tbody>
              {snapshot.holdings.length === 0 && (
                <tr><td colSpan={8} className="muted" style={{ textAlign: "center" }}>Tiểu khoản này không có vị thế cổ phiếu.</td></tr>
              )}
              {snapshot.holdings.map((holding, index) => {
                const pnl = numericValue(holding.unrealized_pnl);
                const weight = summary.valuationComplete && stockWeightBasisVerified ? numericValue(holding.weight) : null;
                const quoteDate = quoteDateLabel(holding);
                const unitCost = unitPricePresentation(holding.average_cost);
                return (
                  <tr key={`${holding.ticker}-${index}`}>
                    <td><Link className="ticker-link" to={`/asset/${holding.ticker}`}>{holding.ticker}</Link></td>
                    <td className="number">{formattedQuantity(holding.quantity)}</td>
                    <td className="number">{formattedQuantity(holding.sellable_quantity)}</td>
                    <td className="number" title={unitCost.raw}>{unitCost.display}</td>
                    <td className="number portfolio-quote-cell">
                      <strong title={rawValueTitle(holding.market_price)}>{formattedQuotePrice(holding.market_price)}</strong>
                      <small>{quoteSourceLabel(holding)}</small>
                      <small>{quoteDate ?? "SSI chưa cung cấp ngày/giờ giá"}</small>
                    </td>
                    <td className="number" title={rawValueTitle(holding.market_value)}>{formattedMoney(holding.market_value)}</td>
                    <td className="number">
                      <span title={rawValueTitle(holding.unrealized_pnl)} className={`price-pill ${pnl == null ? "" : pnl >= 0 ? "up" : "down"}`}>
                        {pnl == null ? "Chưa đủ giá hoặc giá vốn" : `${pnl >= 0 ? "+" : ""}${money.format(pnl)}`}
                      </span>
                    </td>
                    <td className="number">{weight == null ? "—" : `${(weight * 100).toFixed(1)}%`}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {holdingReportedValues.length > 0 && (
          <details className="portfolio-provider-values">
            <summary>Giá trị vị thế do SSI báo cáo ({holdingReportedValues.length} mã)</summary>
            <p className="muted" style={{ marginTop: 8 }}>Giữ riêng giá trị SSI ở từng vị thế và giá trị tính từ số lượng × giá hiện có; hai số có thể khác do thời điểm hoặc cách SSI ghi nhận.</p>
            <div className="table-wrap compact" style={{ marginTop: 8 }}>
              <table>
                <thead><tr><th>Mã CK</th><th className="number">Giá trị vị thế SSI</th><th className="number">Giá trị số lượng × giá</th></tr></thead>
                <tbody>
                  {holdingReportedValues.map((holding, index) => (
                    <tr key={`${holding.ticker}-provider-value-${index}`}>
                      <td><strong>{holding.ticker}</strong></td>
                      <td className="number" title={rawValueTitle(holding.provider_market_value)}>{formattedProviderMoney(holding.provider_market_value)}</td>
                      <td className="number" title={rawValueTitle(holding.market_value)}>{formattedMoney(holding.market_value)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
        {snapshot.holdings.length > 0 && (
          <details style={{ marginTop: 16 }}>
            <summary>Trường vị thế SSI bổ sung</summary>
            <p className="muted" style={{ marginTop: 8 }}>Các số dưới đây được giữ riêng theo trường SSI và không cộng gộp vì có thể chồng lấp ý nghĩa.</p>
            <div className="table-wrap compact" style={{ marginTop: 8 }}>
              <table>
                <thead><tr><th>Mã CK</th><th>Trường và giá trị SSI</th></tr></thead>
                <tbody>
                  {snapshot.holdings.map((holding, index) => {
                    const extras = ([
                      ["block_quantity", "Phong tỏa"], ["restricted_quantity", "Hạn chế"],
                      ["mortgage_quantity", "Thế chấp"], ["dividend_quantity", "Cổ tức"],
                      ["buying_quantity", "Đang mua"], ["bought_quantity", "Đã mua"],
                      ["selling_quantity", "Đang bán"], ["sold_quantity", "Đã bán"],
                      ["t1_sell_quantity", "Bán T1"], ["t2_sell_quantity", "Bán T2"],
                    ] satisfies Array<[keyof Holding, string]>).filter(([field]) => holding[field] != null);
                    return (
                      <tr key={`${holding.ticker}-extras-${index}`}>
                        <td><strong>{holding.ticker}</strong></td>
                        <td className="portfolio-extra-fields">
                          {extras.length === 0 ? "SSI không trả trường bổ sung cho mã này." : extras.map(([field, label]) => (
                            <span key={field}>{label}: <strong>{formattedQuantity(holding[field])}</strong></span>
                          ))}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </section>

      <p className="notice" style={{ marginTop: 24 }}>
        <ShieldCheck size={16} />
        <span>
          {overview.warnings.length > 0
            ? formatProviderWarnings(overview.warnings)
            : "Không có cảnh báo từ snapshot SSI."}
        </span>
      </p>
    </main>
  );
}
