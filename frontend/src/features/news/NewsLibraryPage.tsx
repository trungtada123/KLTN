import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { CalendarDays, ChevronLeft, ChevronRight, Database, ExternalLink, FileText, RefreshCw, Search } from "lucide-react";
import { Link } from "react-router";

import { queryApi } from "../../api/queryApi";
import { evidenceTime, safeSourceUrl } from "./ClaimEvidence";

const LIBRARY_LIMIT = 50;
const PAGE_SIZE = 10;

export function NewsLibraryPage() {
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [page, setPage] = useState(1);
  const hasShownNewsArticles = useRef(false);

  useEffect(() => {
    const timeout = window.setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => window.clearTimeout(timeout);
  }, [search]);

  const library = useQuery({
    queryKey: ["news-library", LIBRARY_LIMIT, debouncedSearch],
    queryFn: () => queryApi.newsLibrary(LIBRARY_LIMIT, debouncedSearch),
    placeholderData: (previousData) => previousData,
    staleTime: 30_000,
  });

  const searching = search.trim() !== debouncedSearch || library.isPlaceholderData;
  const loadedItems = library.data?.items ?? [];
  const items = searching ? [] : loadedItems;
  const sources = new Set(items.map((item) => item.source.trim().toLocaleLowerCase("vi-VN")).filter(Boolean));
  const filteredArticles = library.data?.filtered_articles ?? library.data?.total_articles ?? loadedItems.length;
  const pageCount = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const visiblePage = Math.min(page, pageCount);
  const visibleStart = items.length === 0 ? 0 : (visiblePage - 1) * PAGE_SIZE + 1;
  const visibleEnd = Math.min(visiblePage * PAGE_SIZE, items.length);
  const pageItems = items.slice((visiblePage - 1) * PAGE_SIZE, visiblePage * PAGE_SIZE);
  const showNewsIntro = items.length > 0 && !hasShownNewsArticles.current;

  useEffect(() => {
    setPage(1);
  }, [debouncedSearch, library.data?.items]);

  useEffect(() => {
    if (items.length > 0) hasShownNewsArticles.current = true;
  }, [items.length]);

  return (
    <main className="page-shell news-library-page concept-page concept-news-page">
      <header className="concept-page-heading">
        <div>
          <p className="concept-eyebrow">Kho nghiên cứu</p>
          <h1>Thư viện tin</h1>
          <p className="concept-page-subtitle">Tin đã lưu để đọc lại, đối chiếu nguồn và theo dõi mốc thời gian.</p>
        </div>
        <Link to="/chat" state={{ newsMode: "snapshot", newConversation: true }} className="secondary-button news-library-ask concept-secondary-action">
          Hỏi Astro Fi về tin đã lưu
        </Link>
      </header>

      {library.isLoading && !library.data ? (
        <section className="state-panel state-loading" aria-live="polite">
          <div className="state-mark"><Database size={22} /></div>
          <div>
            <p className="state-label">Kho tin / đang tải</p>
            <h2>Đang mở thư viện</h2>
            <p className="muted">Đang đọc danh mục tin và các phiên bản nguồn đã lưu.</p>
          </div>
        </section>
      ) : library.isError || !library.data ? (
        <section className="state-panel state-error" role="alert">
          <div className="state-mark"><Database size={22} /></div>
          <div>
            <p className="state-label">Kho tin / chưa truy cập được</p>
            <h2>Chưa tải được thư viện</h2>
            <p className="muted">{library.error instanceof Error ? library.error.message : "Kho tin tạm thời không truy cập được."}</p>
            <button className="secondary-button" type="button" onClick={() => void library.refetch()} style={{ marginTop: 16 }}>
              Thử lại
            </button>
          </div>
        </section>
      ) : (
        <>
          <section className="news-library-overview concept-news-coverage" aria-label="Tổng quan thư viện">
            <p>
              <strong>{library.data.total_articles.toLocaleString("vi-VN")}</strong> bài đã lưu
              <span aria-hidden="true"> · </span>
              <strong>{library.data.total_versions.toLocaleString("vi-VN")}</strong> phiên bản nguồn
              <span aria-hidden="true"> · </span>
              <strong>{sources.size.toLocaleString("vi-VN")}</strong> nguồn trong kết quả đang hiển thị
            </p>
            <div className="news-library-policy">
              <Database size={15} aria-hidden="true" />
              <span>
                {library.data.storage === "database" ? "Lưu trong kho dữ liệu" : "Thư viện tin"} · {library.data.content_policy === "excerpts_and_links"
                  ? "Trích đoạn và liên kết được lưu theo chính sách nguồn. Mở bài gốc để đọc đầy đủ."
                  : "Mở liên kết để đọc bài gốc."}
              </span>
            </div>
          </section>

          <section className="news-library-list panel concept-news-list" aria-labelledby="news-library-list-title">
            <div className="panel-heading news-library-list-heading">
              <div>
                <h2 id="news-library-list-title"><FileText size={18} /> Bài viết và nguồn</h2>
                <p className="muted" aria-live="polite">
                  {searching
                    ? "Đang tìm trong toàn bộ thư viện…"
                    : debouncedSearch
                      ? `Thư viện có ${filteredArticles.toLocaleString("vi-VN")} kết quả phù hợp; API đã tải ${loadedItems.length.toLocaleString("vi-VN")} bài gần nhất.`
                      : `Thư viện có ${filteredArticles.toLocaleString("vi-VN")} bài; API đã tải ${loadedItems.length.toLocaleString("vi-VN")} bài gần nhất (tối đa ${LIBRARY_LIMIT}).`}
                </p>
              </div>
              <button
                className="secondary-button news-library-refresh"
                type="button"
                disabled={library.isFetching}
                onClick={() => void library.refetch()}
                aria-label="Làm mới thư viện"
              >
                <RefreshCw size={15} className={library.isFetching ? "news-library-spinning" : undefined} />
                <span>{library.isFetching ? "Đang làm mới" : "Làm mới"}</span>
              </button>
            </div>

            <label className="news-library-search" htmlFor="news-library-search">
              <Search size={16} aria-hidden="true" />
              <input
                id="news-library-search"
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Tìm tiêu đề, nguồn hoặc mã cổ phiếu"
              />
            </label>

            {items.length === 0 ? (
              <div className={`news-library-empty ${searching ? "is-searching" : ""}`} aria-live={searching ? "polite" : undefined}>
                {searching ? (
                  <>
                    <h3>Đang tìm bài phù hợp</h3>
                    <p className="muted">Kết quả sẽ xuất hiện sau khi tra cứu toàn bộ thư viện.</p>
                  </>
                ) : !debouncedSearch ? (
                  <>
                    <h3>Chưa có bài báo trong kho</h3>
                    <p className="muted">Khi nguồn tin được thu thập, các bài sẽ xuất hiện ở đây để bạn mở lại và đối chiếu.</p>
                  </>
                ) : (
                  <>
                    <h3>Không tìm thấy bài phù hợp</h3>
                    <p className="muted">Thử một tiêu đề, tên nguồn hoặc mã cổ phiếu khác.</p>
                  </>
                )}
              </div>
            ) : (
              <div className="news-library-items">
                {pageItems.map((item, index) => {
                  const url = safeSourceUrl(item.url);
                  return (
                    <article className={`news-library-item ${showNewsIntro && index < 4 ? "is-intro" : ""}`} key={item.id}>
                      <div className="news-library-item-main">
                        <p className="news-library-source">{item.source || "Nguồn chưa xác định"}</p>
                        <h3>{item.title || "Bài viết không có tiêu đề"}</h3>
                        <div className="news-library-dates">
                          <span><CalendarDays size={14} /> Đăng {evidenceTime(item.published_at)}</span>
                          {item.available_at && <span>Lưu từ {evidenceTime(item.available_at)}</span>}
                          {item.updated_at && <span>Kho cập nhật {evidenceTime(item.updated_at)}</span>}
                        </div>
                        {item.tickers.length > 0 && (
                          <div className="news-library-tickers" aria-label="Mã cổ phiếu liên quan">
                            {item.tickers.map((ticker) => (
                              <Link key={ticker} to={`/asset/${encodeURIComponent(ticker)}`}>{ticker}</Link>
                            ))}
                          </div>
                        )}
                      </div>
                      <div className="news-library-item-actions">
                        <span className="news-library-version">{item.version_count} phiên bản</span>
                        {url && <a href={url} target="_blank" rel="noopener noreferrer">Đọc bài gốc <ExternalLink size={14} /></a>}
                      </div>
                    </article>
                  );
                })}
                <nav className="news-library-pagination" aria-label="Điều hướng bài viết">
                  <span className="news-library-page-range">Bài {visibleStart}–{visibleEnd} trong {items.length} bài đã tải</span>
                  <div>
                    <button type="button" onClick={() => setPage((current) => Math.max(1, current - 1))} disabled={visiblePage <= 1} aria-label="Trang trước">
                      <ChevronLeft size={16} /> Trước
                    </button>
                    <span className="news-library-page-number">Trang {visiblePage} / {pageCount}</span>
                    <button type="button" onClick={() => setPage((current) => Math.min(pageCount, current + 1))} disabled={visiblePage >= pageCount} aria-label="Trang sau">
                      Sau <ChevronRight size={16} />
                    </button>
                  </div>
                </nav>
                {filteredArticles > loadedItems.length && (
                  <p className="news-library-limit-note">
                    Còn {Math.max(0, filteredArticles - loadedItems.length).toLocaleString("vi-VN")} kết quả ngoài danh sách đã tải. Thu hẹp tìm kiếm để tìm thêm bài trong thư viện.
                  </p>
                )}
              </div>
            )}
          </section>
        </>
      )}
    </main>
  );
}
