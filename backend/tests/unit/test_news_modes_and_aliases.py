"""Source intent and issuer aliases stay consistent across saved/live entry points."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from app.api.v1 import news_query, query
from app.contexts.news.application.planner import (
    _search_intent_text,
    infer_news_mode,
    plan_news_query,
    requires_news,
    resolve_news_mode,
    resolve_tickers,
    saved_only_news_requested,
)
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.providers import DiscoveryResult, _relevance
from app.contexts.news.infrastructure.retrieval import _query_terms
from app.core.config import Settings
from test_conversation_history import (
    _fake_query,
    _new_conversation,
    _request,
)
from test_conversation_history import (
    history_client as history_client,
)
from test_news_api import AS_OF
from test_news_api import news_client as news_client


@pytest.mark.parametrize("instant", [
    "1990-01-01T00:00:00+07:00", "1990-01-01T00:00:00+00:00",
])
def test_historical_midnight_never_displays_an_inverted_range(instant):
    planned = plan_news_query(
        "Tin tức HPG ngày 01/01/1990 có gì?", context_as_of=datetime.fromisoformat(instant),
    )
    assert planned.window_start <= planned.window_end <= planned.as_of
    result = NewsService().answer(planned, [])
    assert "ngày đăng đúng 01/01/1990" in result["answer"]
    assert "31/12/1989" not in result["answer"]


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Tóm tắt tin đã lưu về HPG", "snapshot"),
        ("Tin HPG trong thư viện tin có gì đáng chú ý?", "snapshot"),
        ("Latest saved news about Techcombank", "snapshot"),
        ("Tin tức mới nhất Techcombank", "live"),
        ("Tin mới về giá thép và xuất khẩu", "live"),
        ("Hôm nay có gì mới về lãi suất?", "live"),
        ("Cập nhật tin FPT live", "live"),
        ("Tin mới về FPT trong kho đã lưu", "snapshot"),
        ("Tóm tắt tin FPT đã có, không cần tìm trên web", "snapshot"),
        ("Tin gần đây về giá thép, không cần tìm tin mới trên web", "snapshot"),
        ("Chỉ đọc kho, tóm tắt các bài viết về cổ tức của HPG", "snapshot"),
        ("Đọc tin trên web và đối chiếu với bài đã lưu về HPG", "live"),
        ("Tìm trên web tin mới về FPT, so với những tin trong kho", "live"),
        ("Tìm tin mới về FPT trên web, đối chiếu với bài đã lưu", "live"),
        ("Cập nhật số liệu BCTC HPG hôm nay", None),
        ("Tìm trên web giá đóng cửa HPG hôm nay", None),
        ("So với lần xem trước có gì mới?", None),
        ("HPG đã công bố cổ tức", None),
    ],
)
def test_auto_mode_recognizes_news_source_intent_without_treating_past_tense_as_saved(
    question, expected
):
    assert infer_news_mode(question) == expected
    assert resolve_news_mode(question, default_mode="live") == (expected or "live")
    if expected is not None:
        assert requires_news(question)


def test_mode_selector_overrides_intent_but_historical_boundary_always_wins():
    assert resolve_news_mode("Tin đã lưu HPG", "live") == "live"
    assert resolve_news_mode("Tin mới nhất HPG", "snapshot") == "snapshot"
    assert resolve_news_mode("Tin mới nhất HPG", "live", historical=True) == "snapshot"
    assert resolve_news_mode("Tin HPG", "live", default_mode="snapshot") == "live"


@pytest.mark.parametrize("boundary", ["? ", ". ", "! ", "; ", "\n"])
def test_web_request_does_not_inherit_negation_from_the_preceding_sentence(boundary):
    question = f"TCB có tin kinh doanh trong 72 giờ qua không{boundary}Tìm thêm trên web."

    assert not saved_only_news_requested(question)
    assert infer_news_mode(question) == "live"
    assert resolve_news_mode(question, default_mode="snapshot") == "live"


@pytest.mark.parametrize("restriction", ["Không tìm thêm trên web.", "Đừng tìm trên web."])
def test_explicit_web_restriction_still_overrides_live_selection(restriction):
    question = f"TCB có tin kinh doanh trong 72 giờ qua không? {restriction}"

    assert saved_only_news_requested(question)
    assert infer_news_mode(question) == "snapshot"
    assert resolve_news_mode(question, requested_mode="live") == "snapshot"


def test_explicit_web_source_on_an_already_classified_news_followup():
    question = "So với trước, tìm web cho AAA"
    assert infer_news_mode(question) is None
    assert infer_news_mode(question, assume_news=True) == "live"
    assert infer_news_mode("So với lần xem trước có gì mới?", assume_news=True) is None


@pytest.mark.parametrize("framing", ["đã lưu", "trong kho tin", "trong thư viện tin"])
def test_saved_framing_does_not_hide_a_relevant_article_or_remove_specific_topic(framing):
    document = NewsDocument(
        id="news_hpg_saved_intent",
        source_id="cafef",
        source_name="CafeF",
        source_type="media",
        canonical_url="https://cafef.vn/hoa-phat-thong-bao-co-tuc.chn",
        title="Hòa Phát thông báo cổ tức",
        text="Hòa Phát thông báo cổ tức tiền mặt cho cổ đông trong báo cáo của tập đoàn.",
        published_at=AS_OF - timedelta(hours=2),
        first_seen_at=AS_OF - timedelta(hours=1),
        ingested_at=AS_OF - timedelta(hours=1),
        available_at=AS_OF - timedelta(hours=1),
        tickers=["HPG"],
        retention="excerpt",
    )
    planned = plan_news_query(f"Tóm tắt tin HPG {framing}", context_as_of=AS_OF)
    assert "da" not in planned.keywords and "luu" not in planned.keywords
    assert NewsService().answer(planned, [document])["status"] == "success"
    wrong_topic = plan_news_query(
        f"Tin HPG {framing} về hợp đồng", context_as_of=AS_OF
    )
    assert NewsService().answer(wrong_topic, [document])["status"] == "insufficient_evidence"
    specific = plan_news_query(f"Tin HPG {framing} về cổ tức", context_as_of=AS_OF)
    assert "tuc" in specific.keywords
    assert NewsService().answer(specific, [document])["status"] == "success"


@pytest.mark.parametrize(
    ("requested", "title", "matches"),
    [
        ("Techcombank TCB", "Techcombank công bố kết quả kinh doanh", True),
        ("VCB", "Vietcombank công bố điều chỉnh vốn", True),
        ("HPG", "Hòa Phát thông báo cổ tức", True),
        ("HPG", "Hãng xe Chery nâng tỷ lệ nội địa hóa, phát triển nhà cung ứng", False),
        ("TCB", "Vietcombank công bố kết quả kinh doanh", False),
        ("FPT", "FPT Telecom mở rộng mạng cáp quang", False),
        ("VND stock", "Tỷ giá USD/VND và dòng tiền 100 tỷ VND", False),
        ("XYZ", "XYZ công bố kết quả kinh doanh", True),
    ],
)
def test_discovery_uses_canonical_issuer_aliases_and_keeps_ambiguity_guards(
    requested, title, matches
):
    result = DiscoveryResult(source_id="cafef", url="https://cafef.vn/test.chn", title=title)
    assert (_relevance(result, f"Tin tức {requested}") > 0) is matches


def test_company_alias_respects_punctuation_between_clauses():
    out_of_scope = "Chery xây dựng lộ trình nội địa hóa, phát triển mạng lưới nhà cung ứng."
    assert "HPG" not in resolve_tickers(out_of_scope)
    assert resolve_tickers("Thép Hòa Phát công bố kết quả kinh doanh.") == ["HPG"]
    assert resolve_tickers("Thép Hoà-Phát công bố kết quả kinh doanh.") == ["HPG"]


@pytest.mark.parametrize(
    ("question", "ticker", "company"),
    [
        ("HPG có tin gì mới trong 7 ngày qua? Dẫn nguồn và ngày đăng.", "HPG", "HPG"),
        (
            "Trong các tin HPG đã lưu, có sự kiện nào đáng chú ý? Dẫn nguồn và ngày đăng.",
            "HPG", "HPG",
        ),
        (
            "Chỉ đọc kho tin HPG đã lưu rồi tóm tắt các sự kiện có nguồn và ngày đăng.",
            "HPG", "HPG",
        ),
        ("Techcombank có tin gì trong 7 ngày qua? Dẫn nguồn và ngày đăng.", "TCB", "Techcombank"),
        ("TCB có tin gì trong 7 ngày qua? Dẫn nguồn và ngày đăng.", "TCB", "Techcombank"),
    ],
)
def test_source_date_presentation_preserves_preregistered_news_evidence(question, ticker, company):
    document = NewsDocument(
        id=f"news_presentation_{ticker}", source_id="cafef", source_name="CafeF",
        source_type="media", canonical_url=f"https://cafef.vn/test-{ticker.lower()}.chn",
        title=f"{company} công bố kết quả kinh doanh",
        text=f"{ticker} công bố kết quả kinh doanh trong báo cáo đã đăng.",
        published_at=AS_OF - timedelta(hours=2), first_seen_at=AS_OF - timedelta(hours=1),
        ingested_at=AS_OF - timedelta(hours=1), available_at=AS_OF - timedelta(hours=1),
        tickers=[ticker], retention="excerpt",
    )
    planned = plan_news_query(question, context_as_of=AS_OF)
    assert planned.tickers == [ticker]
    assert not (_query_terms(planned) & {"dan", "nguon", "doc", "roi"})
    result = NewsService().answer(planned, [document])
    assert result["status"] == "success"
    assert {claim["ticker"] for claim in result["claims"]} == {ticker}
    assert planned.question == question


def test_presentation_cleanup_preserves_topics_new_questions_and_publication_filters():
    source_capital = plan_news_query(
        "Tin HPG về nguồn vốn? Dẫn nguồn và ngày đăng.", context_as_of=AS_OF
    )
    assert {"nguon", "von"} <= _query_terms(source_capital)
    registration = "Tin HPG về ngày đăng ký cuối cùng? Dẫn nguồn và ngày đăng."
    assert "ngay dang ky" in _search_intent_text(registration)
    assert {"ky", "cuoi", "cung"} <= _query_terms(
        plan_news_query(registration, context_as_of=AS_OF)
    )
    second = plan_news_query(
        "Tin HPG? Dẫn nguồn và ngày đăng. Còn hợp đồng ZZX?", context_as_of=AS_OF
    )
    assert {"hop", "dong", "zzx"} <= _query_terms(second)
    historical = plan_news_query(
        "Tin HPG ngày 01/01/1990? Dẫn nguồn và ngày đăng.", context_as_of=AS_OF
    )
    assert historical.explicit_window and historical.window_end.year == 1990
    assert historical.window_start <= historical.window_end
    variant = plan_news_query(
        "Tin HPG về cổ tức. Vui lòng cho biết nguồn và ngày công bố.", context_as_of=AS_OF
    )
    assert _query_terms(variant) == {"tuc"}
    # A substantive instruction is kept whole rather than cut after “nguồn”.
    assert "nguon von" in _search_intent_text("Tin HPG? Dẫn nguồn vốn và ngày đăng ký.")


def _configure_mode_client(monkeypatch, *, default_mode="live"):
    settings = Settings(
        news_mode=default_mode,
        news_retrieval="bm25",
        llm_enabled=False,
        ssi_live_enabled=False,
    )
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    monkeypatch.setattr(query.gemini_text_to_sql, "enabled", lambda: False)
    original_planner = news_query.plan_news_query

    def pinned_clock(question, **kwargs):
        kwargs["context_as_of"] = kwargs.get("context_as_of") or AS_OF
        return original_planner(question, **kwargs)

    monkeypatch.setattr(news_query, "plan_news_query", pinned_clock)


def test_auto_saved_query_uses_saved_evidence_without_discovery(news_client, monkeypatch):
    client, _, _ = news_client
    _configure_mode_client(monkeypatch)

    def forbidden(*_args):
        pytest.fail("Saved-only intent must never construct a live collector")

    monkeypatch.setattr(news_query, "collector", forbidden)
    response = client.post("/api/v1/query", json={"question": "Tóm tắt tin đã lưu FPT"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "success"
    assert response.json()["claims"][0]["ticker"] == "FPT"


def test_explicit_live_overrides_saved_text_and_keeps_provider_failure_visible(
    news_client, monkeypatch
):
    client, _, _ = news_client
    _configure_mode_client(monkeypatch, default_mode="snapshot")
    calls = []

    class FailedDiscovery:
        async def collect(self, planned, **_kwargs):
            calls.append(planned.mode)
            return [], ["SearxNG discovery provider failed."]

    monkeypatch.setattr(news_query, "collector", lambda *_args: FailedDiscovery())
    response = client.post(
        "/api/v1/query",
        json={"question": "Tin đã lưu FPT", "options": {"news_mode": "live"}},
    )
    assert response.status_code == 200, response.text
    assert calls == ["live"]
    data = response.json()
    assert data["status"] == "success"
    assert data["claims"]
    assert "SearxNG discovery provider failed." in data["warnings"]


def test_auto_saved_mixed_query_never_reads_current_market_data(news_client, monkeypatch):
    client, _, _ = news_client
    _configure_mode_client(monkeypatch)

    def forbidden(*_args):
        pytest.fail("Saved-only mixed query must not call live providers")

    monkeypatch.setattr(news_query, "collector", forbidden)
    monkeypatch.setattr(query, "_query_market", forbidden)
    response = client.post(
        "/api/v1/query", json={"question": "Giá cổ phiếu FPT và tin đã lưu về FPT"}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "partial"
    assert {claim["claim_type"] for claim in data["claims"]} == {"fact"}
    assert "market_snapshot_not_in_news_manifest" in data["warnings"]


def test_inferred_saved_mode_persists_for_followup_and_explicit_fresh_intent_replaces_it(
    history_client, monkeypatch
):
    client, _ = history_client
    key = "n" * 64
    conversation_id = str(_new_conversation(client, key)["id"])
    calls = _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}
    for question in ("Tin đã lưu FPT", "Còn VCB thì sao?", "Còn TCB có tin mới nhất?"):
        response = client.post(
            "/api/v1/query",
            headers=headers,
            json=_request(question, conversation_id, str(uuid4())),
        )
        assert response.status_code == 200, response.text
    assert [request.options.news_mode for request in calls] == ["snapshot", "snapshot", "live"]
    detail = client.get(f"/api/v1/conversations/{conversation_id}", headers=headers).json()
    assert detail["turns"][0]["request_options"]["news_mode"] is None
    assert detail["turns"][0]["request_context"]["resolved_options"]["news_mode"] == "snapshot"
    assert detail["turns"][1]["request_context"]["resolved_options"]["news_mode"] == "snapshot"
