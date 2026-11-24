from copy import deepcopy

from app.contexts.query.application.market_narrative import (
    annotate_news_price_context,
    market_narrative,
    market_period_comparison,
)


def section(fields, rows):
    columns, lineage = [], {}
    for name, label, kind, unit, source in fields:
        columns.append({"name": name, "description": label, "kind": kind, "unit": unit})
        lineage[name] = [source] if source else []
    return {
        "status": "complete",
        "task": {"entities": [{"ticker": "AAA"}]},
        "market_query": {"columns": columns, "rows": rows, "verification": "read_only_sql_execution"},
        "sql_trace": {"status": "COMPLETED", "column_lineage": lineage},
    }


def test_open_and_close_with_new_symbol_and_date_use_observed_values():
    market = section([
        ("session", "Ngày giao dịch", "date", "", "price_bars.ts"),
        ("start", "Giá mở cửa", "number", "VND", "price_bars.open"),
        ("last", "Giá đóng cửa", "number", "đồng", "price_bars.close"),
        ("literal", "Số thiếu căn cứ", "number", "đồng", None),
    ], [{"session": "2026-10-12", "start": "9120", "last": "8970", "literal": "99999"}])
    answer = market_narrative(market, "Tóm tắt phiên từ giá mở cửa tới đóng cửa.")
    assert answer == ("Phiên 12/10/2026, AAA mở cửa ở 9.120 đồng và đóng cửa ở 8.970 đồng. "
                      "Giá đóng cửa thấp hơn lúc mở cửa 150 đồng.")
    missing = deepcopy(market)
    missing["market_query"]["rows"][0]["last"] = None
    assert market_narrative(missing, "Nhận xét phiên.") is None


def test_narrative_preserves_other_observed_session_metrics():
    market = section([
        ("session", "Ngày giao dịch", "date", "", "price_bars.ts"),
        ("start", "Giá mở cửa", "number", "VND", "price_bars.open"),
        ("last", "Giá đóng cửa", "number", "VND", "price_bars.close"),
        ("high", "Giá cao nhất", "number", "VND", "price_bars.high"),
    ], [{"session": "2026-10-12", "start": "9120", "last": "8970", "high": "9250"}])
    answer = market_narrative(market, "Tóm tắt phiên từ giá mở cửa tới đóng cửa, cho cả giá cao nhất.")
    assert "giá cao nhất là 9.250 đồng" in answer


def test_reported_exchange_is_short_context_for_an_open_close_summary():
    market = section([
        ("exchange", "Sàn giao dịch", "text", "", "instruments.exchange"),
        ("session", "Ngày giao dịch của phiên", "date", "", "price_bars.ts"),
        ("start", "Giá mở cửa trong phiên", "number", "VND", "price_bars.open"),
        ("last", "Giá đóng cửa trong phiên", "number", "đồng", "price_bars.close"),
    ], [{"exchange": "HNX", "session": "2026-10-12", "start": "9120", "last": "8970"}])
    answer = market_narrative(market, "Tóm tắt phiên và giá mở cửa, đóng cửa.")
    assert "AAA trên HNX mở cửa ở 9.120 đồng và đóng cửa ở 8.970 đồng." in answer
    assert "Giá đóng cửa thấp hơn lúc mở cửa 150 đồng." in answer


def test_volume_peak_compares_published_volume_with_its_average():
    field = "price_bars.volume"
    market = section([
        ("peak_day", "Ngày sôi động nhất", "date", "", "price_bars.ts"),
        ("actual", "Khối lượng giao dịch trong phiên", "number", "cổ phiếu", field),
        ("average", "Khối lượng bình quân", "number", "shares per session", field),
    ], [{"peak_day": "2026-10-13", "actual": 8000, "average": 5000}])
    assert market_narrative(market, "Tóm tắt phiên sôi động nhất so với bình quân.") == (
        "Phiên 13/10/2026 có khối lượng giao dịch cao nhất của AAA, đạt 8.000 cổ phiếu. "
        "Khối lượng phiên này cao hơn mức bình quân 5.000 cổ phiếu/phiên 60,00%."
    )


def test_increase_order_uses_signed_values_across_tickers():
    market = section([
        ("ticker", "Mã", "text", "", "instruments.ticker"),
        ("pct", "Mức thay đổi", "number", "%", "price_bars.close"),
    ], [{"ticker": "AAA", "pct": "1.2"}, {"ticker": "BBB", "pct": "-3.1"}])
    answer = market_narrative(market, "Nhận xét giá đóng cửa thay đổi và mã nào tăng mạnh hơn.")
    assert "AAA tăng 1,20%, còn BBB giảm 3,10%" in answer
    assert "AAA tăng mạnh hơn BBB." in answer


def test_general_small_results_preserve_source_units_and_labels_as_prose():
    market = section([
        ("count", "Số phiên có dữ liệu", "number", "phiên", "price_bars.ts"),
        ("amount", "tổng giá trị giao dịch", "number", "đồng", "price_bars.value"),
    ], [{"count": 9, "amount": 29945}])
    assert market_narrative(market, "Tóm tắt.") == (
        "Với AAA, số phiên có dữ liệu là 9 phiên, tổng giá trị giao dịch là 29.945 đồng."
    )


def test_volume_comparison_distinguishes_shares_from_a_calculated_percentage():
    source = "price_bars.volume"
    market = section([
        ("ticker", "Mã", "text", "", "instruments.ticker"),
        ("volume", "Khối lượng trong phiên", "number", "cổ phiếu", source),
        ("baseline", "Khối lượng bình quân", "number", "cổ phiếu", source),
        ("pct", "Thay đổi so với bình quân", "number", "%", source),
    ], [{"ticker": "AAA", "volume": 600, "baseline": 400, "pct": "50"},
        {"ticker": "BBB", "volume": 30, "baseline": 50, "pct": "-40"}])
    answer = market_narrative(market, "So khối lượng phiên này với bình quân của từng mã.")
    assert "AAA cao hơn mức bình quân của chính mã này 50,00%" in answer
    assert "BBB thấp hơn mức bình quân của chính mã này 40,00%" in answer


def test_closing_peak_handles_a_signed_change_and_does_not_need_a_second_label_for_the_end():
    close = "price_bars.close"
    market = section([
        ("peak_day", "Ngày đạt đỉnh", "date", "", "price_bars.ts"),
        ("peak", "Đỉnh đóng cửa", "number", "VND trên mỗi cổ phiếu", close),
        ("last_day", "Ngày giao dịch cuối cùng", "date", "", "price_bars.ts"),
        ("last", "Giá đóng cửa ngày cuối", "number", "đồng/cổ phiếu", close),
        ("pct", "Phần trăm thấp hơn đỉnh", "number", "%", close),
    ], [{"peak_day": "2026-10-13", "peak": 7500, "last_day": "2026-10-15", "last": 6000, "pct": "-20"}])
    answer = market_narrative(market, "Tóm tắt đỉnh đóng cửa và giá cuối kỳ.")
    assert "AAA đạt mức đóng cửa cao nhất 7.500 đồng/cổ phiếu" in answer
    assert "thấp hơn đỉnh 20,00%" in answer


def test_closing_peak_can_describe_an_undated_extreme_without_inventing_the_date():
    close = "price_bars.close"
    market = section([
        ("day", "Ngày giao dịch", "date", "", "price_bars.ts"),
        ("peak", "Đỉnh đóng cửa", "number", "đồng/cổ phiếu", close),
        ("last", "Giá đóng cửa", "number", "đồng/cổ phiếu", close),
    ], [{"day": "2026-10-15", "peak": 7500, "last": 6000}])
    answer = market_narrative(market, "Giải thích giá thấp hơn đỉnh đóng cửa.")
    assert "7.500 đồng/cổ phiếu trong giai đoạn" in answer
    assert "thấp hơn đỉnh 20,00%" in answer


def test_market_news_causes_have_an_explicit_limit_without_changing_source_claims():
    news = {"service": "news", "answer": "Đã tìm thấy một bài.", "claims": [{"source_url": "https://example.test/a"}]}
    data = [{"service": "market", "answer": "Có giá đóng cửa."}, news]
    annotate_news_price_context(data, "Có tin nào giúp giải thích diễn biến giá cổ phiếu không?")
    annotate_news_price_context(data, "Có tin nào giúp giải thích diễn biến giá cổ phiếu không?")
    assert news["answer"].count("Chưa đủ căn cứ để kết luận nguyên nhân biến động giá.") == 1
    assert news["claims"] == [{"source_url": "https://example.test/a"}]


def test_model_sql_comparison_of_grouped_endpoints_uses_observed_prices():
    market = section([
        ("ticker", "Mã", "text", "", "instruments.ticker"),
        ("b", "Giá đóng cửa tại ngày cuối kỳ", "number", "đồng/cổ phiếu", "price_bars.close"),
        ("x", "Ngày giao dịch đầu tiên", "date", "", "price_bars.ts"),
        ("a", "Giá đóng cửa tại ngày đầu kỳ", "number", "đồng/cổ phiếu", "price_bars.close"),
        ("y", "Ngày giao dịch cuối cùng", "date", "", "price_bars.ts"),
        ("p", "Tỷ lệ thay đổi giá", "number", "%", "price_bars.close"),
    ], [
        {"ticker": "AAA", "x": "2026-10-01", "y": "2026-10-30", "a": 15000, "b": 13000, "p": -13.33},
        {"ticker": "BBB", "x": "2026-10-01", "y": "2026-10-30", "a": 10000, "b": 12800, "p": 28},
    ])
    market["task"]["entities"].append({"ticker": "BBB"})
    market["sql_trace"].update(sql_origin="model", model_review={"performed": True})
    question = "So sánh giá đóng cửa AAA và BBB trong tháng 10/2026."
    answer = market_period_comparison(market, question)
    assert "01/10/2026 đến phiên 30/10/2026" in answer
    assert "AAA giảm 13,33%" in answer and "BBB tăng 28,00%" in answer

    market["market_query"]["rows"][1]["y"] = "2026-10-29"
    assert market_period_comparison(market, question) is None
