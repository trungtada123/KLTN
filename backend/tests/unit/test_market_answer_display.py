"""User-visible result completeness; no provider/SQL accuracy is asserted here."""

from datetime import date
from decimal import Decimal

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.ai_query_runtime import render_market_section
from app.integrations.telegram.presentation import render_answer


def task(**changes):
    return QueryTask.model_validate(
        {
            "task_id": "price",
            "service": "market",
            "operation": "quote",
            "interpreted_question": "Tra dữ liệu thị trường đã yêu cầu",
            "entities": [{"mention": "AAA", "ticker": "AAA"}],
            "metrics": ["price_bars.close"],
            "time_scope": {"kind": "latest_available"},
            **changes,
        }
    )


@pytest.mark.parametrize("symbols", [("FPT", "VCB"), ("FPT", "VCB", "SSI", "HPG", "ACB")])
def test_market_query_rows_keep_verified_observations_in_telegram(symbols):
    closes = ["46850", "50300", "32100", "24600", "123400"]
    rows = [
        {"ticker": ticker, "session": "2026-11-23", "close": price}
        for ticker, price in zip(symbols, closes[:len(symbols)], strict=True)
    ]
    table = {
        "rows": rows,
        "columns": [
            {"name": "ticker", "description": "Mã", "kind": "text"},
            {"name": "session", "description": "Phiên", "kind": "date"},
            {
                "name": "close", "description": "Giá đóng cửa",
                "kind": "number", "unit": "đồng/cổ phiếu",
            },
        ],
    }
    result = render_market_section(task(), {"status": "complete", "market_query": table})
    telegram = "\n".join(render_answer({**result, "status": "success"}).parts)

    assert "Mã: FPT · Phiên: 2026-11-23 · Giá đóng cửa: 46.850 đồng/cổ phiếu" in telegram
    assert "Mã: VCB · Phiên: 2026-11-23 · Giá đóng cửa: 50.300 đồng/cổ phiếu" in telegram
    assert result["market_query"]["rows"] == rows
    if len(rows) > 4:
        assert "Hiển thị 4/5 dòng dữ liệu thị trường." in telegram
        assert "Mã: ACB" not in telegram
    else:
        assert "Hiển thị" not in telegram


@pytest.mark.parametrize("mode", ["fixed_source_replay", "refresh_failed", "historical"])
@pytest.mark.parametrize("status", ["unavailable", "review_required"])
def test_execution_failure_survives_supplementary_source_notices(mode, status):
    section = {
        "status": status,
        "answer": "Truy vấn chưa hoàn tất trong thời gian cho phép.",
        "source_update": {"mode": mode},
    }
    result = render_market_section(task(), section)
    assert result["answer"].startswith(section["answer"])
    assert result["claims"] == []
    assert result["status"] == status


@pytest.mark.parametrize("day", ["2026-11-07", "2026-11-08", "2026-11-09"])
def test_missing_source_names_requested_date_without_substituting_another_day(day):
    query = task(time_scope={"kind": "date", "date": day})
    result = render_market_section(
        query, {"status": "source_limited", "market": {"entities": {"AAA": {"status": "NO_DATA"}}}}
    )
    assert day in result["answer"]
    assert result["claims"] == []
    assert "báo cáo không công bố" not in result["answer"]
    if date.fromisoformat(day).weekday() >= 5:
        assert "không lấy phiên khác" in result["answer"]
    else:
        assert "Thứ Bảy" not in result["answer"] and "Chủ nhật" not in result["answer"]


@pytest.mark.parametrize(
    "currency,first,last,shown_first,shown_last",
    [("VND", "21350.000000", "21300.000000", "21.350", "21.300"),
     ("USD", "4.5", "9", "4,5", "9"), ("EUR", "20", "20", "20", "20")],
)
def test_return_shows_both_verified_prices_and_dates_in_main_answer(
    currency, first, last, shown_first, shown_last,
):
    inputs = [
        {"date": "2024-01-03", "value": Decimal(first)},
        {"date": "2024-02-07", "value": Decimal(last)},
    ]
    result = render_market_section(
        task(
            operation="return",
            time_scope={"kind": "date_range", "start": "2024-01-03", "end": "2024-02-07"},
        ),
        {
            "status": "complete",
            "market": {
                "entities": {
                    "AAA": {"status": "ANSWERABLE", "value": Decimal("0"), "inputs": inputs}
                }
            },
        },
        {"AAA": currency},
    )
    for row, shown in zip(inputs, (shown_first, shown_last), strict=True):
        year, month, day = row["date"].split("-")
        assert f"{day}/{month}/{year}: {shown} {currency}/cổ phiếu" in result["answer"]
    assert result["claims"][0]["value"]["inputs"] == inputs


@pytest.mark.parametrize("raw,shown", [("21350.000000", "21.350"), ("21350.012300", "21.350,0123")])
def test_price_answer_uses_vietnamese_format_and_preserves_exact_claim(raw, shown):
    amount = Decimal(raw)
    inputs = [{"date": "2026-11-11", "value": amount}]
    result = render_market_section(
        task(), {"market": {"entities": {"AAA": {
            "status": "ANSWERABLE", "value": amount, "inputs": inputs,
        }}}}, {"AAA": "VND"},
    )
    assert f"giá đóng cửa: {shown} VND/cổ phiếu" in result["answer"]
    assert result["claims"][0]["value"]["value"].as_tuple() == amount.as_tuple()
    assert result["claims"][0]["value"]["inputs"] == inputs


@pytest.mark.parametrize('asset_type,expected',[
    ('Index','điểm'),('Future','đơn vị giá hợp đồng từ nguồn'),
    ('ETF Product','VND/chứng chỉ quỹ'),('UNKNOWN','đơn vị giá nguồn chưa xác định'),
])
def test_whole_market_asset_prices_do_not_all_claim_vnd_per_share(asset_type,expected):
    amount=Decimal('1928.81')
    section={'market':{'entities':{'AAA':{'status':'ANSWERABLE','value':amount,
        'inputs':[{'date':'2026-11-13','value':amount}]}}}}
    result=render_market_section(task(),section,{'AAA':'VND'},{'AAA':asset_type})
    assert expected in result['answer']
    assert 'VND/cổ phiếu' not in result['answer']
    assert result['claims'][0]['value']['unit']==expected


@pytest.mark.parametrize("kind,channel,expected", [
    ("latest_available", "daily_summary_snapshot", "giá theo bản tổng hợp ngày SSI"),
    ("matched_trade", "ssi_v3_trade", "Khớp lúc 14:19:31 ngày 11/11/2026 (giờ Việt Nam)"),
])
def test_market_quote_labels_source_kind_and_verified_trade_time(kind, channel, expected):
    result = render_market_section(
        task(quote_kind=kind, metrics=["quote_events.price"]),
        {"status": "complete", "market": {"entities": {"AAA": {
            "status": "ANSWERABLE", "value": "21050", "inputs": [{
                "date": "2026-11-11",
                "source_row": {"channel": channel, "event_time": "2026-11-11T07:19:31Z"},
            }],
        }}}},
        {"AAA": "VND"},
    )
    assert expected in result["answer"]
    assert "21.050 VND/cổ phiếu" in result["answer"]


def test_missing_matched_trade_has_explicit_source_message_and_no_price_claim():
    result = render_market_section(
        task(
            quote_kind="matched_trade", metrics=["quote_events.price"],
            time_scope={"kind": "date", "date": "2026-11-11"},
        ),
        {"status": "source_limited", "market": {"entities": {"AAA": {"status": "NO_DATA"}}}},
    )
    assert "Chưa có bản ghi khớp lệnh SSI đã xác minh tại ngày 2026-11-11" in result["answer"]
    assert not result["claims"]


@pytest.mark.parametrize(
    "second_value,second_date,second_currency,expected,status",
    [
        ("51000", "2026-11-11", "VND", "BBB cao hơn AAA **29.800 VND/cổ phiếu**", "complete"),
        ("21200", "2026-11-11", "VND", "AAA và BBB có cùng mức giá", "complete"),
        ("51000", "2026-11-10", "VND", "thuộc những phiên khác nhau", "source_limited"),
        ("51000", "2026-11-11", "USD", "cùng đơn vị tiền tệ", "source_limited"),
        (None, "2026-11-11", "VND", "Chưa đủ giá theo phiên", "source_limited"),
    ],
)
def test_daily_price_comparison_uses_only_comparable_results(
    second_value, second_date, second_currency, expected, status,
):
    compare = task(
        operation="compare",
        metrics=["price_bars.open"],
        parameters={"comparison": "side_by_side"},
        entities=[{"mention": "AAA", "ticker": "AAA"}, {"mention": "BBB", "ticker": "BBB"}],
    )

    def observation(raw, day):
        if raw is None:
            return {"status": "NO_DATA", "inputs": []}
        return {"status": "ANSWERABLE", "value": Decimal(raw), "inputs": [{"date": day}]}

    entities = {
        "AAA": observation("21200", "2026-11-11"),
        "BBB": observation(second_value, second_date),
    }
    result = render_market_section(
        compare, {"status": "complete", "market": {"entities": entities}},
        {"AAA": "VND", "BBB": second_currency},
    )
    assert expected in result["answer"]
    assert result["status"] == status
    assert result["claims"][0]["value"]["value"] == Decimal("21200")
    if status == "source_limited":
        assert "29.800" not in result["answer"]


@pytest.mark.parametrize("same_baseline", [True, False])
def test_opening_strength_shows_both_operands_and_compares_the_percentage(same_baseline):
    query = task(
        operation="compare",
        metrics=["price_bars.open"],
        parameters={"comparison": "percent_change", "baseline": "previous_trading_session"},
        entities=[{"mention": "AAA", "ticker": "AAA"}, {"mention": "BBB", "ticker": "BBB"}],
    )

    def gap(previous, current, value, baseline_date):
        return {
            "status": "ANSWERABLE", "value": Decimal(value), "inputs": [
                {"date": baseline_date, "value": Decimal(previous), "role": "previous_close"},
                {"date": "2026-11-11", "value": Decimal(current), "role": "target_open"},
            ],
        }

    entities = {
        "AAA": gap("20000", "21000", "5", "2026-11-10"),
        "BBB": gap("50000", "50500", "1", "2026-11-10" if same_baseline else "2026-11-09"),
    }
    result = render_market_section(
        query, {"status": "complete", "market": {"entities": entities}},
        {"AAA": "VND", "BBB": "VND"},
    )
    assert "AAA: +5,00%" in result["answer"]
    assert "BBB: +1,00%" in result["answer"]
    assert "Mở cửa 11/11/2026 ở 21.000 VND/cổ phiếu" in result["answer"]
    assert "đóng cửa 10/11/2026 ở 20.000 VND/cổ phiếu" in result["answer"]
    assert result["claims"][0]["value"]["inputs"] == entities["AAA"]["inputs"]
    assert result["claims"][0]["value"]["unit"] == "%"
    if same_baseline:
        assert "AAA mở cửa mạnh hơn BBB" in result["answer"]
        assert "4,00 điểm phần trăm" in result["answer"]
    else:
        assert result["status"] == "source_limited"
        assert "chưa thể xếp hạng trực tiếp" in result["answer"]
        assert "mở cửa mạnh hơn" not in result["answer"]


def test_missing_metric_in_explicit_window_keeps_source_limit_and_window():
    result = render_market_section(
        task(time_scope={"kind": "date_range", "start": "2023-02-01", "end": "2023-03-01"}),
        {"status": "source_limited", "market": {"entities": {"AAA": {"status": "MISSING_METRIC"}}}},
    )
    assert "2023-02-01 đến 2023-03-01" in result["answer"]
    assert result["status"] == "source_limited" and not result["claims"]


def _statistic_result(values, value, dates=("2026-11-06", "2026-11-09", "2026-11-10")):
    return {
        "status": "ANSWERABLE",
        "value": Decimal(value),
        "inputs": [
            {"date": day, "value": Decimal(amount)}
            for day, amount in zip(dates, values, strict=True)
        ],
        "sample_count": len(dates),
    }


@pytest.mark.parametrize(
    "aggregation,amount,level,dates",
    [
        ("max", "52500", "cao nhất", "06/11/2026, 10/11/2026"),
        ("min", "50800", "thấp nhất", "09/11/2026"),
    ],
)
def test_market_extrema_show_all_verified_sessions(aggregation, amount, level, dates):
    output = _statistic_result(("52500", "50800", "52500"), amount)
    result = render_market_section(
        task(operation="aggregate", aggregation=aggregation),
        {"status": "complete", "market": {"entities": {"AAA": output}}},
        {"AAA": "VND"},
    )
    assert result["status"] == "complete"
    assert f"Đạt mức {level} vào phiên {dates}." in result["answer"]
    assert result["claims"][0]["value"]["inputs"] == output["inputs"]


@pytest.mark.parametrize("same_sessions", [True, False])
def test_average_volume_comparison_requires_the_same_individual_sessions(same_sessions):
    first = _statistic_result(("18201780",) * 3, "18201780.000000")
    second_dates = ("2026-11-06", "2026-11-09" if same_sessions else "2026-11-08", "2026-11-10")
    second = _statistic_result(("7866480",) * 3, "7866480.000000", second_dates)
    result = render_market_section(
        task(operation="compare", aggregation="mean", metrics=["price_bars.volume"],
             parameters={"comparison": "difference"}, entities=[
                 {"mention": "AAA", "ticker": "AAA"}, {"mention": "BBB", "ticker": "BBB"},
             ]),
        {"status": "complete", "market": {"entities": {"AAA": first, "BBB": second}}},
    )
    assert "18.201.780 cổ phiếu/phiên" in result["answer"]
    assert "7.866.480 cổ phiếu/phiên" in result["answer"]
    assert result["claims"][0]["value"]["value"].as_tuple() == first["value"].as_tuple()
    if same_sessions:
        assert result["status"] == "complete"
        assert "AAA cao hơn BBB **10.335.300 cổ phiếu/phiên**" in result["answer"]
    else:
        assert result["status"] == "source_limited"
        assert "tập phiên khác nhau" in result["answer"]
        assert "10.335.300" not in result["answer"]


def test_average_comparison_uses_exact_rows_even_when_sql_rounded_equal_results_differ():
    first = _statistic_result(("2", "3", "3"), "2.67")
    second = _statistic_result(("3", "2", "3"), "2.6667")
    result = render_market_section(
        task(operation="compare", aggregation="mean", metrics=["price_bars.volume"],
             parameters={"comparison": "difference"}, entities=[
                 {"mention": "AAA", "ticker": "AAA"}, {"mention": "BBB", "ticker": "BBB"},
             ]),
        {"status": "complete", "market": {"entities": {"AAA": first, "BBB": second}}},
    )
    assert "cùng kết quả" in result["answer"]
    assert "cao hơn" not in result["answer"]


def test_percent_display_rounds_only_the_user_visible_return():
    raw = "0.196850393700787401574803149606300"
    output = _statistic_result(("50800", "50900"), raw, ("2026-11-06", "2026-11-11"))
    result = render_market_section(
        task(operation="return"), {"status": "complete", "market": {"entities": {"AAA": output}}},
        {"AAA": "VND"},
    )
    assert "+0,20%" in result["answer"]
    assert raw not in result["answer"]
    assert result["claims"][0]["value"]["value"].as_tuple() == Decimal(raw).as_tuple()
