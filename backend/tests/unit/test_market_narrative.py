from copy import deepcopy

from app.contexts.query.application.market_narrative import market_narrative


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
    answer = market_narrative(market, "Viết đoạn ngắn từ giá mở cửa tới đóng cửa.")
    assert answer == ("Phiên 12/10/2026, AAA mở cửa ở 9.120 đồng và đóng cửa ở 8.970 đồng. "
                      "Giá đóng cửa thấp hơn lúc mở cửa 150 đồng.")
    missing = deepcopy(market)
    missing["market_query"]["rows"][0]["last"] = None
    assert market_narrative(missing, "Nhận xét phiên.") is None


def test_volume_peak_compares_published_volume_with_its_average():
    field = "price_bars.volume"
    market = section([
        ("peak_day", "Ngày sôi động nhất", "date", "", "price_bars.ts"),
        ("peak", "Khối lượng giao dịch lớn nhất", "number", "cổ phiếu", field),
        ("average", "Khối lượng bình quân", "number", "shares per session", field),
    ], [{"peak_day": "2026-10-13", "peak": 8000, "average": 5000}])
    assert market_narrative(market, "Tóm tắt thanh khoản.") == (
        "Phiên 13/10/2026 có khối lượng giao dịch cao nhất của AAA, đạt 8.000 cổ phiếu. "
        "Khối lượng phiên này cao hơn bình quân 60,00% (5.000 cổ phiếu/phiên)."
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
