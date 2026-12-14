import { MarketSqlTrace } from "./MarketSqlTrace";
import { ChartNoAxesCombined, ChevronDown, Database } from "lucide-react";

import type { QueryClaim, QuerySection } from "../../types/api";
import { hasSimulatedMarketClaims } from "../news/newsPresentation";

// Reuse the server's formatted amount verbatim. If an answer includes any
// other prose, keep the full Markdown instead of dropping qualifications.
export function dailyPriceCard(answer: string, claims: QueryClaim[]) {
  if (!claims.length || claims.length > 2) return null;
  const [heading = "", ...lines] = answer.trim().split(/\r?\n\s*\r?\n/);
  const session = /^\*\*([A-Z0-9]+) · phiên (\d{2}\/\d{2}\/\d{4})\*\*$/.exec(heading);
  const source = lines.pop();
  if (!session || source !== "Nguồn: SSI FCData V3 · Parquet ngày (1D)." || lines.length !== claims.length) return null;
  const prices = [];
  for (const [index, statement] of lines.entries()) {
    const claim = claims[index];
    const match = /^(Giá (?:mở cửa|cao nhất|thấp nhất|đóng cửa) (?:gốc|đã điều chỉnh)): \*\*([\d.,]+) (đồng\/cổ phiếu)\*\*\.$/.exec(statement);
    if (!match || !claim || claim.ticker !== session[1] || claim.source !== "SSI FCData V3 Parquet"
      || claim.statement !== statement) return null;
    prices.push({ label: match[1], amount: match[2], unit: match[3] });
  }
  return <div className="market-quote">
    <div className="market-quote-session">
      <strong>{session[1]}</strong><span>Phiên {session[2]}</span>
    </div>
    <dl className="market-answer-facts">
      {prices.map(({ label, amount, unit }, index) => <div key={index}>
        <dt>{label}</dt>
        <dd>{amount}<small>{unit}</small></dd>
      </div>)}
    </dl>
    <p className="market-quote-source"><Database size={14} aria-hidden="true" />{source}</p>
  </div>;
}

type MarketQuery = NonNullable<QuerySection["market_query"]>;
type Column = MarketQuery["columns"][number];
type ComparisonRow = { ticker: string; start: unknown; end: unknown; delta?: unknown; change: number; rawChange: unknown };
type Comparison = { days: [string, string] | null; rows: ComparisonRow[]; unit: string; prices: [Column, Column]; delta?: Column };

const PERCENT = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const MARKET_DATE = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit", month: "2-digit", year: "numeric", timeZone: "Asia/Ho_Chi_Minh",
});
const MARKET_TIME = new Intl.DateTimeFormat("vi-VN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23", timeZone: "Asia/Ho_Chi_Minh",
});
const DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/;
const TICKER_NAMES = ["ticker", "symbol", "ma_chung_khoan", "ma_co_phieu"];
const CURRENCY_NAMES = ["currency", "currency_code", "dong_tien", "tien_te", "don_vi_tien_te"];
const PARAGRAPH_FORMAT = /\b(?:(?:viet|ke|tra loi|dien giai|trinh bay)(?: lai)? (?:bang |thanh |duoi dang |duoi hinh thuc )?(?:mot |moi )?(?:doan|vai cau|\d+\s*(?:[-–]\s*\d+\s*)?cau)|(?:nhu|kieu) (?:mot )?ban tin|(?:khong can|dung|khong duoc|khong muon) (?:dung |lap |tao |hien |trinh bay )?(?:dang |thanh )?bang)\b/u;
const TABLE_FORMAT = /\b(?:(?:dang|thanh|bang) (?:mot )?bang|(?:lap|tao|ve|cho|hien) (?:tui |toi |minh |em )?(?:xem |mot )?bang|bang (?:so sanh|doi chieu|liet ke|thong ke|chi tiet|so lieu))\b/u;
const BY_SESSION = /\b(?:tung phien(?: giao dich)?|tung ngay giao dich|chi tiet theo phien)\b/u;

function marketPresentation(question: string): "paragraph" | "table" | "auto" {
  const folded = question.toLocaleLowerCase("vi-VN").normalize("NFD")
    .replace(/\p{M}/gu, "").replaceAll("đ", "d");
  if (PARAGRAPH_FORMAT.test(folded)) return "paragraph";
  if (TABLE_FORMAT.test(folded) || BY_SESSION.test(folded)) return "table";
  if (/\b(?:tom tat|nhan xet)\b/u.test(folded)) return "paragraph";
  if (/\bliet ke\b/u.test(folded)) return "table";
  return "auto";
}

function isLongSessionSeries(query: MarketQuery): boolean {
  if (query.rows.length <= 4) return false;
  const [date, otherDate] = query.columns.filter(column => column.kind === "date");
  if (!date || otherDate || !query.columns.some(column => column.kind === "number")) return false;
  const days = query.rows.map(row => marketDate(row[date.name]));
  return days.every(day => day?.length === 10) && new Set(days).size > 1;
}

function marketUnit(column: Column): string {
  const unit = column.unit.trim();
  if (column.kind !== "number" || /^(?:none|không đơn vị)$/i.test(unit)) return "";
  if (/^(?:%|percent|phần trăm)$/i.test(unit)) return "%";
  if (/^(?:vnd|vnđ|đồng)(?:\s*(?:\/|mỗi|trên)\s*(?:một\s+)?cổ phiếu)$/i.test(unit)) return "đồng/cổ phiếu";
  if (/^cổ phiếu\s*(?:\/|mỗi|trên)\s*(?:một\s+)?phiên$/i.test(unit) ||
      /^shares?\s*(?:\/|per)\s*(?:bar|session)$/i.test(unit)) return "cổ phiếu/phiên";
  if (/^shares?$/i.test(unit)) return "cổ phiếu";
  if (/^sessions?$/i.test(unit)) return "phiên";
  return unit;
}

function finiteNumber(value: unknown): number | null {
  if (typeof value !== "number" && (typeof value !== "string" || !DECIMAL.test(value))) return null;
  const amount = Number(value);
  return Number.isFinite(amount) ? amount : null;
}

function formatPercent(amount: number, isChange = true): string {
  if (amount !== 0 && Math.abs(amount) < 0.005) {
    if (amount < 0) return "Giảm <0,01%";
    return isChange ? "Tăng <0,01%" : "<0,01%";
  }
  return `${isChange && amount > 0 ? "+" : ""}${PERCENT.format(amount === 0 ? 0 : amount)}%`;
}

function marketDate(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const dateOnly = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (dateOnly) return `${dateOnly[3]}/${dateOnly[2]}/${dateOnly[1]}`;
  if (!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(value)) return null;
  const iso = value.replace(" ", "T");
  const hasOffset = /(?:Z|[+-]\d{2}:\d{2})$/.test(iso);
  const stamp = new Date(hasOffset ? iso : `${iso}+07:00`);
  if (Number.isNaN(stamp.getTime())) return null;
  const day = MARKET_DATE.format(stamp);
  const time = MARKET_TIME.format(stamp);
  return time === "00:00:00" && stamp.getUTCMilliseconds() === 0 ? day : `${day} ${time}`;
}

function columnDate(column: Column): string | null {
  const label = column.description;
  const iso = label.match(/\b\d{4}-\d{2}-\d{2}\b/)?.[0];
  if (iso) return marketDate(iso);
  const local = label.match(/\b(\d{1,2})\/(\d{1,2})\/(\d{4})\b/);
  return local ? `${local[1]?.padStart(2, "0")}/${local[2]?.padStart(2, "0")}/${local[3]}` : null;
}

function displayCell(value: unknown, column: Column, percentIsChange = false): string {
  if (value == null) return "—";
  const raw = String(value);
  if (column.kind === "date") return marketDate(value) ?? raw;
  if (column.kind === "boolean" && typeof value === "boolean") return value ? "Có" : "Không";
  if (column.kind !== "number") return raw;
  const amount = finiteNumber(value);
  if (marketUnit(column) === "%" && amount !== null) return formatPercent(amount, percentIsChange);
  const match = DECIMAL.exec(raw);
  if (!match) return raw;
  const [, sign = "", digits = "", decimals = ""] = match;
  const fraction = decimals.replace(/0+$/, "");
  const whole = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  return sign + whole + (fraction ? "," + fraction.slice(0, 6) + (fraction.length > 6 ? "…" : "") : "");
}

function displayLabel(column: Column): string {
  const labels: Record<string, string> = {
    ticker: "Mã", symbol: "Mã", ma_chung_khoan: "Mã", ma_co_phieu: "Mã", dong_tien: "Tiền tệ",
    start_date: "Ngày đầu kỳ", end_date: "Ngày cuối kỳ",
    ngay_bat_dau: "Ngày đầu kỳ", ngay_ket_thuc: "Ngày cuối kỳ", gia_dau_ky: "Giá đầu kỳ",
    gia_cuoi_ky: "Giá cuối kỳ", ty_suat_sinh_loi: "Thay đổi", ty_le_thay_doi: "Thay đổi",
    close_start: "Giá đầu kỳ", close_end: "Giá cuối kỳ", percent_return: "Thay đổi",
  };
  const known = labels[column.name];
  if (known) return known;
  const label = column.description.trim() || column.name;
  const tradingDay = label.match(/\b\d{1,2}\/\d{1,2}(?:\/\d{4})?\b/)?.[0];
  if (tradingDay && /^giá đóng cửa\s+(?:vào\s+)?(?:ngày|phiên)\b/i.test(label)) {
    return `Đóng cửa ${tradingDay}`;
  }
  const compactLabels: [RegExp, string][] = [
    [/^số (?:lượng )?phiên giao dịch(?:\b|$)/i, "Số phiên"],
    [/^tổng khối lượng(?:\s+cổ phiếu)?\s+giao dịch(?:\b|$)/i, "Tổng khối lượng"],
    [/^khối lượng giao dịch bình quân\s+mỗi phiên(?:\b|$)/i, "Bình quân mỗi phiên"],
    [/^ngày có khối lượng giao dịch (?:cao|lớn) nhất(?:\b|$)/i, "Phiên có khối lượng cao nhất"],
    [/^khối lượng giao dịch của phiên (?:cao|lớn) nhất(?:\b|$)/i, "Khối lượng phiên cao nhất"],
    [/^ngày có mức giá đóng cửa cao nhất(?:\b|$)/i, "Ngày đạt đỉnh"],
    [/^(?:mức )?giá đóng cửa cao nhất(?:\b|$)/i, "Giá đóng cửa cao nhất"],
    [/^ngày giao dịch cuối kỳ(?=\s|$)/i, "Ngày cuối kỳ"],
    [/^mức thay đổi (?:tuyệt đối )?(?:về )?giá(?=\s|$)/i, "Chênh lệch giá"],
    [/^tỷ lệ phần trăm (?:thay đổi giá|giá thay đổi)(?=\s|$)/i, "Thay đổi (%)"],
    [/^tỷ lệ phần trăm giá cuối kỳ thấp hơn(?:\b|$)/i, "Thấp hơn đỉnh"],
  ];
  return compactLabels.find(([pattern]) => pattern.test(label))?.[1] ?? label;
}

function signedPercentage(column: Column): boolean {
  if (marketUnit(column) !== "%") return false;
  const label = column.description.toLocaleLowerCase("vi-VN");
  if (/tuyệt đối|thấp hơn|cao hơn|mức giảm từ|tỷ trọng|tỉ trọng/.test(label)) return false;
  return /thay đổi|tăng trưởng|sinh lợi|tăng.*giảm/.test(label)
    || /(?:^|_)(?:change|return|ty_le_thay_doi|ty_suat_sinh_loi)(?:_|$)/i.test(column.name);
}

export function marketCloseComparison(section?: QuerySection): Comparison | null {
  const query = section?.market_query;
  if (section?.service !== "market" || section.status !== "complete" || !query ||
      query.rows.length < 2) return null;
  const lineage = section.sql_trace?.column_lineage as Record<string, string[] | undefined> | undefined;
  const ticker = query.columns.find(column => column.kind === "text" && (
    TICKER_NAMES.includes(column.name) || lineage?.[column.name]?.includes("instruments.ticker")
  ));
  const currency = query.columns.find(column => column.kind === "text" && (
    CURRENCY_NAMES.includes(column.name) || lineage?.[column.name]?.includes("instruments.currency")
  ));
  const dates = query.columns.filter(column => column.kind === "date");
  const deltaColumns = query.columns.filter(column => column.kind === "number" && marketUnit(column) !== "%"
    && (/^(?:mức )?(?:thay đổi|chênh lệch) (?:tuyệt đối )?(?:về )?giá(?=\s|$)/i.test(column.description)
      || /(?:^|_)(?:price_delta|price_change|change_amount|chenh_lech_gia|thay_doi_gia)(?:_|$)/i.test(column.name)));
  const prices = query.columns.filter(column => column.kind === "number" && marketUnit(column) !== "%"
    && !deltaColumns.includes(column) && (
    lineage?.[column.name]?.includes("price_bars.close") || /\bclose\b/i.test(column.name.replaceAll("_", " "))
    || /(?:^|\s)giá đóng cửa(?=\s|$)/i.test(column.description)
  ));
  const changes = query.columns.filter(column => column.kind === "number" && marketUnit(column) === "%");
  if (!ticker || (dates.length !== 0 && dates.length !== 2) || prices.length !== 2 || deltaColumns.length > 1 ||
      changes.length !== 1 || query.columns.length !== 4 + dates.length + deltaColumns.length + Number(Boolean(currency))) return null;
  const [from, to] = dates;
  const [start, end] = prices;
  const [change] = changes;
  const [delta] = deltaColumns;
  const first = query.rows[0];
  if (!start || !end || !change || !first) return null;
  const unit = marketUnit(start);
  if (!unit || unit !== marketUnit(end)) return null;
  const currencyCode = currency ? first[currency.name] : null;
  if (currency && (typeof currencyCode !== "string" || !/^[A-Z]{3}$/.test(currencyCode))) return null;
  if (delta) {
    const deltaUnit = marketUnit(delta);
    const sameCurrency = unit === "đồng/cổ phiếu" && /^(?:đồng|vnd|vnđ)$/i.test(deltaUnit)
      && (!currencyCode || currencyCode === "VND");
    if (unit !== deltaUnit && !sameCurrency) return null;
  }
  const firstDay = from ? marketDate(first[from.name]) : null;
  const lastDay = to ? marketDate(first[to.name]) : null;
  if (from && to && (!firstDay || !lastDay || firstDay.includes(" ") || lastDay.includes(" ") ||
      firstDay.split("/").reverse().join("-") >= lastDay.split("/").reverse().join("-"))) return null;
  const rows: ComparisonRow[] = [];
  const symbols = new Set<string>();
  for (const row of query.rows) {
    const symbol = row[ticker.name];
    const opening = finiteNumber(row[start.name]);
    const closing = finiteNumber(row[end.name]);
    const pct = finiteNumber(row[change.name]);
    if (typeof symbol !== "string" || !/^[A-Z][A-Z\d&]{1,15}$/.test(symbol) || symbols.has(symbol) ||
        (currency && row[currency.name] !== currencyCode) ||
        (from && marketDate(row[from.name]) !== firstDay) || (to && marketDate(row[to.name]) !== lastDay) ||
        opening === null || closing === null || pct === null || opening <= 0 || closing <= 0 ||
        Math.abs((closing / opening - 1) * 100 - pct) > 0.005) return null;
    const rawDelta = delta ? row[delta.name] : undefined;
    if (delta) {
      const changeAmount = finiteNumber(rawDelta);
      const observed = closing - opening;
      if (changeAmount === null || Math.min(Math.abs(changeAmount - observed),
        Math.abs(changeAmount - Math.abs(observed))) > 0.005) return null;
    }
    symbols.add(symbol);
    rows.push({ ticker: symbol, start: row[start.name], end: row[end.name], delta: rawDelta,
      change: pct, rawChange: row[change.name] });
  }
  const shownUnit = currencyCode && currencyCode !== "VND" && !unit.includes(String(currencyCode))
    ? `${unit} · ${String(currencyCode)}` : unit;
  // Some verified results name their two dated prices in the column descriptions
  // instead of returning the dates in extra result columns.
  const startLabel = firstDay ?? columnDate(start);
  const endLabel = lastDay ?? columnDate(end);
  const days = startLabel && endLabel && startLabel !== endLabel ? [startLabel, endLabel] as [string, string] : null;
  return { days, rows, unit: shownUnit, prices: [start, end], delta };
}

function comparisonHeadline(rows: ComparisonRow[]): string {
  const [low, high] = [...rows].sort((a, b) => a.change - b.change);
  if (rows.length !== 2 || !low || !high) return "So sánh giá đóng cửa";
  if (Math.abs(low.change - high.change) < 0.005) return `${low.ticker} và ${high.ticker} biến động tương đương`;
  if (low.change < 0 && high.change < 0) return `${low.ticker} giảm mạnh hơn ${high.ticker}`;
  if (low.change > 0) return `${high.ticker} tăng mạnh hơn ${low.ticker}`;
  if (low.change < 0 && high.change > 0) return `${low.ticker} giảm, ${high.ticker} tăng`;
  return low.change < 0 ? `${low.ticker} giảm, ${high.ticker} đi ngang` : `${high.ticker} tăng, ${low.ticker} đi ngang`;
}

function priceTone(amount: number | null): string | undefined {
  return amount ? amount > 0 ? "market-answer-up" : "market-answer-down" : undefined;
}

export function MarketSqlAnswer({ section, traceId, comparison, conclusion, savedExplanation, question = "", coveredBySynthesis = false, title: sectionTitle }: {
  section: QuerySection; traceId: string; comparison: Comparison | null;
  conclusion?: string | null;
  savedExplanation?: string;
  question?: string;
  coveredBySynthesis?: boolean;
  title?: string;
}) {
  const query = section.market_query;
  if (!query) return null;
  const simulated = hasSimulatedMarketClaims(section.claims);
  const currencyColumn = query.columns.find(column => column.kind === "text" && (
    CURRENCY_NAMES.includes(column.name) || /^đơn vị tiền tệ(?:\s|$)/i.test(column.description)
  ));
  const hasVndPrices = query.columns.some(column => marketUnit(column) === "đồng/cổ phiếu");
  const redundantCurrency = hasVndPrices && currencyColumn && query.rows.every(row => row[currencyColumn.name] === "VND");
  const columns = redundantCurrency ? query.columns.filter(column => column !== currencyColumn) : query.columns;
  const labels = columns.map(displayLabel);
  const labelFor = (column: Column, index: number) => {
    const label = labels[index];
    return label && labels.indexOf(label) === labels.lastIndexOf(label) ? label : (column.description || column.name);
  };
  const presentation = marketPresentation(question);
  const rowCount = Math.max(query.row_count, query.rows.length);
  const hasLargeTable = rowCount > 4 || rowCount * columns.filter(column => column.kind === "number").length > 10;
  const longSessionSeries = isLongSessionSeries(query);
  const narrative = section.status === "complete" && query.rows.length > 0 ? query.narrative?.trim() : undefined;
  const preferTable = presentation === "table" || (presentation === "auto" && hasLargeTable && !longSessionSeries);
  const collapseData = Boolean(narrative) && !preferTable;
  const showNarrative = collapseData && !coveredBySynthesis;
  const firstRow = !preferTable && query.rows.length === 1 && columns.length > 1
    ? query.rows[0] : undefined;
  const hasMissingData = query.rows.some(row => columns.some(column => row[column.name] == null));
  const source = query.source_context;
  const isSigned = (column: Column) => query.verification !== "scoped_session_range" && signedPercentage(column);
  const takeaway = conclusion || query.conclusion;
  const title = sectionTitle ?? (comparison
    ? (comparison.days && !takeaway ? comparisonHeadline(comparison.rows) : "So sánh giá đóng cửa")
    : simulated ? "Dữ liệu thị trường mô phỏng" : "Dữ liệu thị trường");
  const figures = firstRow ? <dl className="market-answer-facts">
      {columns.map((column, index) => {
        const unit = marketUnit(column);
        const value = firstRow[column.name];
        return <div key={column.name}>
          <dt title={column.description || column.name}>{labelFor(column, index)}</dt>
          <dd title={value == null ? undefined : String(value)}
            className={isSigned(column) ? priceTone(finiteNumber(value)) : undefined}>
            {displayCell(value, column, isSigned(column))}
            {value != null && unit && unit !== "%" && <small>{unit}</small>}
          </dd>
        </div>;
      })}
    </dl> : query.rows.length > 0 && <div className="market-answer-table" tabIndex={0} aria-label="Bảng số liệu thị trường">
      {comparison ? <table className="market-answer-comparison">
        <thead><tr><th scope="col">Mã</th>
          <th scope="col" title={comparison.prices[0].description}>{comparison.days?.[0] ?? "Đầu kỳ"}</th>
          <th scope="col" title={comparison.prices[1].description}>{comparison.days?.[1] ?? "Cuối kỳ"}</th>
          {comparison.delta && <th scope="col">Chênh lệch</th>}<th scope="col">Thay đổi (%)</th></tr></thead>
        <tbody>{comparison.rows.map(row => <tr key={row.ticker}>
          <th scope="row">{row.ticker}</th>
          <td title={String(row.start)}>{displayCell(row.start, comparison.prices[0])}</td>
          <td title={String(row.end)}>{displayCell(row.end, comparison.prices[1])}</td>
          {comparison.delta && <td title={String(row.delta)}>{displayCell(row.delta, comparison.delta)}</td>}
          <td className={priceTone(row.change)} title={String(row.rawChange)}>{formatPercent(row.change)}</td>
        </tr>)}</tbody>
      </table> : <table>
        <thead><tr>{columns.map((column, index) => {
          const unit = marketUnit(column);
          return <th scope="col" key={column.name} title={column.description || column.name}
            className={column.kind === "number" ? "market-answer-number" : undefined}>
            {labelFor(column, index)}{unit && unit !== "%" && <small>{unit}</small>}
          </th>;
        })}</tr></thead>
        <tbody>{query.rows.map((row, index) => <tr key={index}>{columns.map(column => <td
          key={column.name} title={row[column.name] == null ? undefined : String(row[column.name])}
          className={column.kind === "number" ? ["market-answer-number", isSigned(column) && priceTone(finiteNumber(row[column.name]))].filter(Boolean).join(" ") : undefined}>
          {displayCell(row[column.name], column, isSigned(column))}
        </td>)}</tr>)}</tbody>
      </table>}
    </div>;
  return <section className="chat-answer market-sql-answer" aria-label={sectionTitle ?? "Kết quả thị trường"}>
    <div className="market-sql-heading">
      <ChartNoAxesCombined size={19} aria-hidden="true" />
      {comparison && !collapseData ? <header className="market-answer-heading">
        <h3>{title}</h3>
        <p>Giá đóng cửa · {comparison.unit}</p>
      </header> : <h3 className="chat-answer-kicker">{collapseData && !simulated && !sectionTitle ? "Thị trường" : title}</h3>}
    </div>
    {comparison && simulated && !collapseData && <p className="muted">Dữ liệu thị trường mô phỏng</p>}
    {(section.status !== "complete" || !query.rows.length) && <p>{section.answer}</p>}
    {showNarrative && <div className="market-answer-narrative">
      {narrative?.split(/\r?\n\s*\r?\n/).map((paragraph, index) => <p key={index}>{paragraph}</p>)}
    </div>}
    {!collapseData && !coveredBySynthesis && takeaway && <p className="market-answer-conclusion">{takeaway}</p>}
    {!narrative && section.warnings?.includes("market_interpretation_unavailable") && <p className="market-answer-note">
      Dữ liệu đã được xác minh. Diễn giải tự động chưa hoàn tất.
    </p>}
    {collapseData ? <details className="chat-trace-details market-answer-data">
      <summary><span>{longSessionSeries ? `Xem số liệu theo phiên · ${query.rows.length} dòng` : "Xem số liệu"}</span>
        <ChevronDown size={15} aria-hidden="true" /></summary>
      {comparison && <p className="market-answer-note">Giá đóng cửa · {comparison.unit}</p>}
      {figures}
      {hasMissingData && <p className="market-answer-note">Dấu — cho biết cột chưa có dữ liệu.</p>}
    </details> : <>
      {figures}
      {hasMissingData && <p className="market-answer-note">Dấu — cho biết cột chưa có dữ liệu.</p>}
    </>}
    <MarketSqlTrace section={section} />
    <details className="chat-trace-details market-answer-sources">
      <summary><span>Cách tính và nguồn dữ liệu</span><ChevronDown size={15} aria-hidden="true" /></summary>
      {savedExplanation && !narrative && !comparison && !longSessionSeries && <div className="market-answer-explanation">
        {savedExplanation.trim().split(/\r?\n\s*\r?\n/).map((paragraph, index) => <p key={index}>{paragraph}</p>)}
      </div>}
      {query.interpretation && <p>{query.interpretation}</p>}
      {query.assumptions.length > 0 && <ul>{query.assumptions.map((item, index) => <li key={index}>{item}</li>)}</ul>}
      <dl>
        <div><dt>Nguồn</dt><dd>{simulated ? "Dữ liệu mô phỏng" : "SSI FCData"}</dd></div>
        {source?.history_snapshot_id && <div><dt>Snapshot lịch sử</dt><dd><code>{source.history_snapshot_id}</code></dd></div>}
        {source?.history_as_of && <div><dt>Mốc lịch sử</dt><dd title={source.history_as_of}>{marketDate(source.history_as_of) ?? source.history_as_of}</dd></div>}
        {source?.observation_as_of && <div><dt>Mốc quan sát</dt><dd title={source.observation_as_of}>{marketDate(source.observation_as_of) ?? source.observation_as_of}</dd></div>}
        <div><dt>Mã truy vết</dt><dd><code>{traceId}</code></dd></div>
      </dl>
    </details>
  </section>;
}
