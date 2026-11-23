import { useEffect, useRef, useState, type FormEvent } from "react";
import { ArrowDownRight, ArrowUpRight, CircleHelp, Newspaper, PieChart, Send, SlidersHorizontal } from "lucide-react";

import { portfolioAnalysisApi, type PortfolioAnalysisResponse, type PortfolioAnalysisSource } from "../../api/portfolioAnalysisApi";
import { numericValue, quoteDateLabel, quoteSourceLabel } from "./portfolioPresentation";
import type { Holding, PortfolioValue } from "../../types/api";
import "./portfolioAnalysis.css";

const numberFormat = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 2 });
const displayNumber = (value: PortfolioValue | undefined) => {
  const amount = numericValue(value);
  return amount == null ? "Chưa đủ dữ liệu" : numberFormat.format(amount);
};

function HoldingFact({ holding, kind }: { holding: Holding | null; kind: "weight" | "gain" | "loss" }) {
  if (!holding) return <p className="muted">Chưa có vị thế phù hợp.</p>;
  const weight = numericValue(holding.weight);
  return <>
    <strong className="portfolio-fact-value">{holding.ticker}</strong>
    <span>{kind === "weight" ? `${weight == null ? "—" : numberFormat.format(weight * 100)}% phần cổ phiếu` : displayNumber(holding.unrealized_pnl)}</span>
    <details className="portfolio-fact-details">
      <summary>Xem căn cứ</summary>
      <dl>
        <div><dt>Số lượng</dt><dd>{displayNumber(holding.quantity)}</dd></div>
        <div><dt>Giá vốn</dt><dd>{displayNumber(holding.average_cost)}</dd></div>
        <div><dt>Giá thị trường</dt><dd>{displayNumber(holding.market_price)}</dd></div>
        <div><dt>Nguồn giá</dt><dd>{quoteSourceLabel(holding)}</dd></div>
        <div><dt>Phiên giá</dt><dd>{quoteDateLabel(holding)}</dd></div>
      </dl>
    </details>
  </>;
}

export function PortfolioAnalysisPanel({ source, initialResult, onResult, loading, loadError, onRetry }: {
  source: PortfolioAnalysisSource;
  initialResult?: PortfolioAnalysisResponse;
  onResult: (result: PortfolioAnalysisResponse) => void;
  loading: boolean;
  loadError: Error | null;
  onRetry: () => void;
}) {
  const controller = useRef<AbortController | null>(null);
  const previousIntent = useRef<NonNullable<PortfolioAnalysisResponse["interpretation"]> | null>(null);
  const [question, setQuestion] = useState("");
  const [ticker, setTicker] = useState("");
  const [changePercent, setChangePercent] = useState("-10");
  const [answer, setAnswer] = useState<PortfolioAnalysisResponse | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => () => controller.current?.abort(), []);

  async function submit(input: Parameters<typeof portfolioAnalysisApi.analyze>[1]) {
    controller.current?.abort();
    const current = new AbortController();
    controller.current = current;
    setPending(true);
    setError("");
    setAnswer(null);
    try {
      const response = await portfolioAnalysisApi.analyze(source, input, current.signal);
      if (!current.signal.aborted) {
        if (response.interpretation?.status === "ready") previousIntent.current = response.interpretation;
        else if (input?.scenario) previousIntent.current = { status: "ready", intents: ["price_scenario"], ticker: input.scenario.ticker, change_percent: input.scenario.change_percent, source: "form" };
        setAnswer(response);
        onResult(response);
      }
    } catch (cause) {
      if (!current.signal.aborted) setError(cause instanceof Error ? cause.message : "Chưa hoàn tất yêu cầu.");
    } finally {
      if (!current.signal.aborted) setPending(false);
    }
  }

  function ask(event: FormEvent) {
    event.preventDefault();
    if (question.trim()) void submit({ question: question.trim(), previous_intent: previousIntent.current ?? undefined });
  }

  function simulate(event: FormEvent) {
    event.preventDefault();
    const currentHoldings = initialResult?.overview.snapshot.holdings ?? [];
    const selectedTicker = currentHoldings.some((holding) => holding.ticker === ticker) ? ticker : currentHoldings[0]?.ticker;
    if (selectedTicker) void submit({ scenario: { ticker: selectedTicker, change_percent: changePercent } });
  }

  const result = initialResult ?? answer;
  const activeAnswer = answer && initialResult === answer ? answer : null;
  const analysis = result?.analysis;
  const knownHoldings = initialResult?.overview.snapshot.holdings ?? [];
  const selectedTicker = knownHoldings.some((holding) => holding.ticker === ticker) ? ticker : knownHoldings[0]?.ticker ?? "";
  const unknownPrices = analysis?.missing_prices ?? [];
  const unknownCosts = analysis?.missing_costs ?? [];
  const unknownQuantities = analysis?.missing_quantities ?? [];
  const newsItems = result?.news?.items ?? [];

  return <section className="panel portfolio-analysis-panel" aria-labelledby="portfolio-analysis-title">
    <div className="panel-heading">
      <h2 id="portfolio-analysis-title"><PieChart size={18} /> Phân tích danh mục</h2>
      {source.source === "sample" && <span className="portfolio-sample-label">Dữ liệu mẫu</span>}
    </div>
    {loading && <p className="muted" role="status">Đang đọc các chỉ số của danh mục…</p>}
    {loadError && <div className="error-banner" role="alert">
      <span>{loadError.message}</span>
      <button type="button" className="secondary-button" onClick={onRetry}>Thử lại</button>
    </div>}
    {analysis && <>
      {analysis.status === "unsupported" && <div className="portfolio-data-note" role="note">{analysis.notes.map((note) => <p key={note}>{note}</p>)}</div>}
      {analysis.status !== "unsupported" && <>
      <div className="portfolio-analysis-facts">
        <article><h3><PieChart size={16} /> Tỷ trọng lớn nhất</h3><HoldingFact holding={analysis.top_holding} kind="weight" /></article>
        <article><h3><ArrowUpRight size={16} /> Đóng góp lãi</h3><HoldingFact holding={analysis.top_gain} kind="gain" /></article>
        <article><h3><ArrowDownRight size={16} /> Đóng góp lỗ</h3><HoldingFact holding={analysis.top_loss} kind="loss" /></article>
      </div>
      <div className="portfolio-analysis-totals">
        <p><span>Lãi/lỗ chưa thực hiện</span><strong>{displayNumber(analysis.unrealized_pnl)}</strong></p>
        <p><span>HHI phần cổ phiếu</span><strong>{displayNumber(analysis.hhi_points)}{numericValue(analysis.hhi_points) == null ? "" : " / 10.000"}</strong></p>
      </div>
      {unknownPrices.length > 0 && <p className="portfolio-data-note">Chưa có giá của {unknownPrices.join(", ")}. Phần đã định giá là {displayNumber(analysis.priced_market_value)}. Tỷ trọng toàn danh mục còn thiếu căn cứ.</p>}
      {unknownCosts.length > 0 && <p className="portfolio-data-note">Chưa có giá vốn của {unknownCosts.join(", ")}. Lãi/lỗ của những vị thế này và tổng lãi/lỗ chưa đầy đủ.</p>}
      {unknownQuantities.length > 0 && <p className="portfolio-data-note">Chưa có số lượng hợp lệ của {unknownQuantities.join(", ")}.</p>}
      {analysis.valuation_units_status !== "verified" && analysis.valuation_units_status !== "verified_sample" && <p className="portfolio-data-note">Các số ước tính giữ đơn vị từ nguồn. Quy ước đơn vị cần được đối soát với tài khoản SSI.</p>}
      </>}
      <button type="button" className="secondary-button" disabled={pending || !knownHoldings.length} onClick={() => void submit({ include_news: true })}><Newspaper size={15} />Xem tin các mã đang giữ</button>
    </>}
    <div className="portfolio-analysis-tools">
      <form onSubmit={ask} className="portfolio-question-form">
        <label htmlFor="portfolio-question"><CircleHelp size={16} /> Hỏi về danh mục đang xem</label>
        <textarea id="portfolio-question" value={question} onChange={(event) => setQuestion(event.target.value)} maxLength={1000} placeholder="Mã nào đang chiếm nhiều tiền nhất? Các mã tui giữ có tin gì mới?" rows={3} />
        <button type="submit" disabled={pending || !question.trim() || !initialResult}><Send size={15} />{pending ? "Đang xử lý…" : "Gửi câu hỏi"}</button>
      </form>
      <form onSubmit={simulate} className="portfolio-scenario-form">
        <h3><SlidersHorizontal size={16} /> Thử thay đổi giá</h3>
        <div className="portfolio-scenario-fields">
          <label>Mã cổ phiếu<select aria-label="Mã mô phỏng" value={selectedTicker} onChange={(event) => setTicker(event.target.value)} disabled={!knownHoldings.length}>{knownHoldings.map((holding) => <option key={holding.ticker} value={holding.ticker}>{holding.ticker}</option>)}</select></label>
          <label>Thay đổi (%)<input aria-label="Phần trăm thay đổi" type="number" min="-100" max="1000000" step="0.1" required value={changePercent} onChange={(event) => setChangePercent(event.target.value)} /></label>
        </div>
        <p className="muted">Giả định giá các mã khác giữ nguyên.</p>
        <button type="submit" className="secondary-button" disabled={pending || !knownHoldings.length || !changePercent || analysis?.status === "unsupported"}>Tính tác động</button>
      </form>
    </div>
    {pending && <p role="status" className="muted">Đang xử lý yêu cầu cho danh mục này… <button type="button" className="secondary-button" onClick={() => { controller.current?.abort(); setPending(false); }}>Hủy</button></p>}
    {error && <p className="error-banner" role="alert">{error}</p>}
    {activeAnswer && <div className="portfolio-analysis-answer" aria-live="polite">
      {activeAnswer.answer && <p className="portfolio-answer-text">{activeAnswer.answer}</p>}
      {activeAnswer.interpretation?.clarification && activeAnswer.interpretation.clarification !== activeAnswer.answer && <p>{activeAnswer.interpretation.clarification}</p>}
      {activeAnswer.interpretation?.status === "model_unavailable" && <p className="portfolio-data-note">Chưa xử lý được câu hỏi bằng AI. Bạn vẫn có thể xem chỉ số và nhập giả định ở ô bên trên.</p>}
      {activeAnswer.scenario && (activeAnswer.scenario.status === "complete" || activeAnswer.scenario.status === "partial") && <dl className="portfolio-scenario-results">
        <div><dt>Tác động của {activeAnswer.scenario.ticker}</dt><dd>{displayNumber(activeAnswer.scenario.change_value)}</dd></div>
        <div><dt>Thay đổi phần cổ phiếu</dt><dd>{displayNumber(activeAnswer.scenario.portfolio_change_percent)}{numericValue(activeAnswer.scenario.portfolio_change_percent) == null ? "" : "%"}</dd></div>
        <div><dt>Giá trị phần cổ phiếu sau giả định</dt><dd>{displayNumber(activeAnswer.scenario.new_market_value)}</dd></div>
      </dl>}
      {activeAnswer.scenario?.notes?.map((note) => <p className="portfolio-data-note" key={note}>{note}</p>)}
      {activeAnswer.news && <div className="portfolio-news-results">
        <h3><Newspaper size={16} /> Tin liên quan đến mã đang giữ</h3>
        {newsItems.length ? <ul>{newsItems.map((item) => <li key={`${item.ticker}-${item.url}`}><strong>{item.ticker}</strong><a href={item.url} target="_blank" rel="noopener noreferrer">{item.title}</a><small>{item.source}{item.published_at ? ` · ${new Date(item.published_at).toLocaleDateString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" })}` : ""}</small></li>)}</ul> : <p className="muted">{activeAnswer.news.status === "unavailable" ? "Chưa đọc được kho tin trong lượt này." : activeAnswer.news.status === "needs_clarification" ? activeAnswer.news.message ?? "Bạn muốn xem tin trong khoảng thời gian nào?" : "Chưa tìm được bài phù hợp trong kho tin đã lưu."}</p>}
        {newsItems.length > 0 && Boolean(activeAnswer.news.missing_tickers?.length) && <p className="portfolio-data-note">Chưa có tin phù hợp cho {activeAnswer.news.missing_tickers!.join(", ")} trong khoảng đã kiểm.</p>}
      </div>}
    </div>}
  </section>;
}
