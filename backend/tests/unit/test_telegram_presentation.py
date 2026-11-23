import pytest
from app.integrations.telegram.commands import parse_callback_data
from app.integrations.telegram.presentation import (
    format_query_response,
    render_answer,
    safe_http_url,
    safe_public_source_url,
    safe_web_base_url,
    split_telegram_message,
    split_telegram_text,
)

WEB = "https://app.trungai.io.vn"


def test_financial_sources_remain_complete_without_inaccessible_owner_trace():
    payload = {
        "trace_id": "aq_owned", "owner_scoped": True, "status": "success",
        "answer": "PMS được cấp đăng ký lần đầu 21/10/1999.",
        "sections": [{"financial": {
            "turn_id": "turn-pms", "revision": 1,
            "citations": [{"page": 3, "source_id": "pms-3", "quote": "21/10/1999"}],
        }}],
    }
    result = render_answer(payload, web_base_url=WEB, limit=80, max_messages=1)
    assert result.evidence_url is None
    assert "Trang PDF 3" in "\n".join(result.parts)
    assert "21/10/1999" in "\n".join(result.parts)
    assert "Mở bằng chứng" not in str(result.reply_markup)
    assert "astro:menu" in str(result.reply_markup)


def test_two_financial_columns_and_negative_value_keep_both_citations():
    result = render_answer({
        "status": "success", "answer": "Thay đổi −605.485.511 đồng.",
        "sections": [{"financial": {
            "turn_id": "source-shs", "revision": 1, "citations": [
                {"page": 9, "row": 23, "col": 4, "quote": "−507.593.932.411"},
                {"page": 9, "row": 23, "col": 5, "quote": "−506.988.446.900"},
            ],
        }, "verified_numeric": {"report_title": "SHS · Báo cáo 6 tháng 2025"}}],
    })
    text = "\n".join(result.parts)
    expected = ("Cột 4", "Cột 5", "−507.593.932.411", "−506.988.446.900", "SHS")
    assert all(value in text for value in expected)


def test_related_pdf_excerpt_is_preserved_without_treating_it_as_confirmed_answer():
    result = render_answer({
        "trace_id": "aq_owned", "status": "insufficient_evidence",
        "answer": "Chưa tìm thấy lời giải thích nguyên nhân tăng.",
        "financial": {
            "turn_id": "turn-related", "revision": 1, "report_title": "TCB hợp nhất 2025",
            "citations": [], "candidate_sources": [{
                "page": 47, "quote": "Đoạn mô tả quy định về dự trữ bắt buộc.",
                "source_id": "related-note",
            }],
        },
    }, web_base_url=WEB)
    text = "\n".join(result.parts)
    assert "TCB hợp nhất 2025" in text
    assert "Trang PDF 47" in text
    assert "Đoạn mô tả quy định" in text
    assert "chưa xác nhận đáp án" in text
    assert "Có bằng chứng hỗ trợ" not in text


def utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def test_financial_answer_names_verified_pdf_pages_without_a_public_trace_link():
    rendered = render_answer({
        "trace_id": "fr_private",
        "status": "success",
        "answer": "Số dư cuối kỳ là 2.655 đồng.",
        "financial": {"citations": [{"page": 8}, {"page": 8}, {"page": 9}]},
    }, web_base_url=WEB)

    assert "Số dư cuối kỳ là 2.655 đồng." in rendered.parts[0]
    assert "📄 Nguồn BCTC · Trang 8, 9" in rendered.parts[0]
    assert rendered.evidence_url is None
    for row in rendered.reply_markup["inline_keyboard"]:
        assert all("/evidence/" not in button.get("url", "") for button in row)


def test_market_response_keeps_synthesis_status_as_of_and_source_provenance() -> None:
    payload = {
        "trace_id": "tr_a1b2c3",
        "status": "success",
        "answer": "### Giá FPT\n\nGiá **120.000** VND trong phiên `2026-10-02`.",
        "as_of": "2026-10-02T10:30:00+07:00",
        "claims": [
            {
                "ticker": "FPT",
                "metric": "close",
                "value": {"close": 120000, "date": "2026-10-02"},
                "source": "Market snapshot",
                "available_at": "2026-10-02T10:30:00+07:00",
                "support_status": "supported",
            }
        ],
        "warnings": [],
        "dataset_snapshot_id": "market-1",
    }

    rendered = render_answer(payload, web_base_url=WEB)
    text = "".join(rendered.parts)

    assert "Giá FPT\n\nGiá 120.000 VND trong phiên 2026-10-02." in text
    assert "Trạng thái: Đã hoàn tất" in text
    assert "Mốc dữ liệu: 02/10/2026 10:30" in text
    assert "FPT — close: close=120000, date=2026-10-02" in text
    assert "Đối chiếu: Có bằng chứng hỗ trợ" in text
    assert "Nguồn: Market snapshot" in text
    assert "https://app.trungai.io.vn/evidence/tr_a1b2c3" in (rendered.evidence_url or "")


def test_news_response_does_not_invent_ssi_source_and_keeps_verified_url_dates() -> None:
    payload = {
        "trace_id": "tr_news-1",
        "status": "partial",
        "answer": "Theo nguồn đưa tin, doanh nghiệp công bố kế hoạch. [1. Báo X](<https://news.example/story>)",
        "claims": [
            {
                "claim_type": "news_fact",
                "statement": "Doanh nghiệp công bố kế hoạch.",
                "support_status": "reported",
                "source": "Báo X",
                "published_at": "2026-10-01",
                "available_at": "2026-10-02T09:00:00+07:00",
                "evidence": [
                    {
                        "source": "Báo X",
                        "url": "https://news.example/story",
                        "published_at": "2026-10-01",
                        "available_at": "2026-10-02T09:00:00+07:00",
                    }
                ],
            }
        ],
        "warnings": ["news_source_conflict_detected"],
    }

    text = format_query_response(payload)

    assert "Theo nguồn đưa tin, doanh nghiệp công bố kế hoạch." in text
    assert "Báo X" in text
    assert "đăng 01/10/2026" in text
    assert "ghi nhận 02/10/2026 09:00" in text
    assert "https://news.example/story" in text
    assert "Một số nguồn có thông tin mâu thuẫn" in text
    assert "SSI" not in text


def test_news_section_keeps_inline_sources_once_and_preserves_uncited_evidence() -> None:
    reported = {
        "claim_type": "fact",
        "statement": "Doanh nghiệp công bố kế hoạch.",
        "support_status": "reported",
        "source": "Báo X",
        "published_at": "2026-10-01",
        "available_at": "2026-10-02",
        "evidence": [{"source": "Báo X", "url": "https://news.example/plan"}],
    }
    text = format_query_response({
        "status": "partial",
        "sections": [{"service": "news"}],
        "answer": "Doanh nghiệp công bố kế hoạch. [Báo X](https://news.example/plan)",
        "claims": [reported, {
            **reported,
            "statement": "Thông báo tiếp theo đổi ngày chốt.",
            "evidence": [{"source": "Báo X", "url": "https://news.example/change"}],
        }, {
            **reported,
            "statement": "Ngày thanh toán dự kiến là tháng 12.",
        }],
        "warnings": ["RSS discovery failed for Vietstock."],
    })

    assert text.count("Doanh nghiệp công bố kế hoạch.") == 1
    assert text.count("https://news.example/plan") == 2
    assert "đăng 01/10/2026 · ghi nhận 02/10/2026" in text
    assert "Thông báo tiếp theo đổi ngày chốt." in text
    assert "Ngày thanh toán dự kiến là tháng 12." in text
    assert "https://news.example/change" in text
    assert "Chưa tải được tin từ RSS Vietstock trong lượt này." not in text
    assert "Lưu ý:" not in text


def test_mixed_response_keeps_final_synthesized_answer_and_separate_market_news_evidence() -> None:
    payload = {
        "trace_id": "tr_mix_3",
        "status": "success",
        "answer": (
            "### Tổng hợp cuối\n\n"
            "**Diễn biến tin tức:** theo báo chí, kế hoạch đã được công bố. "
            "[Nguồn](https://news.example/a)\n\n"
            "**Thị trường:** FPT đóng cửa 120.000 VND."
        ),
        "claims": [
            {
                "claim_type": "news_fact",
                "statement": "Kế hoạch đã được công bố.",
                "support_status": "reported",
                "evidence": [
                    {
                        "source": "Báo X",
                        "url": "https://news.example/a",
                        "published_at": "2026-10-01",
                    }
                ],
            },
            {
                "claim_type": "market_metric",
                "ticker": "FPT",
                "metric": "close",
                "value": 120000,
                "support_status": "supported",
                "source": "SSI FCData securitiesSummary",
                "available_at": "2026-10-02",
            },
        ],
        "warnings": ["market_and_news_have_separate_provenance"],
    }

    text = format_query_response(payload)

    assert "Tổng hợp cuối" in text
    assert "Diễn biến tin tức: theo báo chí, kế hoạch đã được công bố." in text
    assert "Nguồn — https://news.example/a" in text
    assert "Thị trường: FPT đóng cửa 120.000 VND." in text
    assert "Nguồn: SSI FCData securitiesSummary" in text
    assert "Dữ liệu thị trường và tin tức có nguồn riêng." in text


def test_long_mixed_answer_is_split_without_losing_answer_citations_or_emoji() -> None:
    answer = (
        "📈 Phần tổng hợp giữ nguyên toàn bộ nội dung.\n"
        + ("Diễn biến có nguồn, ngày đăng và kết luận cần đối chiếu. 🌱\n" * 95)
        + "[Bài gốc](https://news.example/final-citation)"
    )
    payload = {
        "trace_id": "tr_long_42",
        "status": "partial",
        "answer": answer,
        "claims": [
            {
                "claim_type": "market_metric",
                "ticker": "FPT",
                "metric": "close",
                "value": 120000,
                "source": "Market snapshot",
                "available_at": "2026-10-02",
            },
            {
                "claim_type": "news_fact",
                "statement": "Bài báo có thông tin cần đọc nguyên văn.",
                "support_status": "reported",
                "evidence": [
                    {
                        "source": "Báo X",
                        "url": "https://news.example/evidence",
                        "published_at": "2026-10-01",
                    }
                ],
            },
        ],
        "warnings": ["news_discovery_unavailable"],
    }

    rendered = render_answer(payload, web_base_url=WEB)
    text = "".join(rendered.parts)

    assert len(rendered.parts) <= 4
    assert all(utf16_length(part) <= 4096 for part in rendered.parts)
    assert "📈" in text and "🌱" in text
    assert "https://news.example/final-citation" in text
    assert text.startswith("📈 Phần tổng hợp giữ nguyên toàn bộ nội dung.")
    assert rendered.omitted_supplementary_details is False


def test_utf16_chunking_never_splits_emoji_or_drops_text() -> None:
    text = "x" * 4095 + "😀" + " tail"

    chunks = split_telegram_text(text)

    assert "".join(chunks) == text
    assert all(utf16_length(chunk) <= 4096 for chunk in chunks)
    assert chunks[0] == "x" * 4095
    assert chunks[1].startswith("😀")


def test_entity_offsets_are_rebased_in_utf16_units_and_unsafe_links_rejected() -> None:
    parts = split_telegram_message(
        "A😀BC",
        [{"type": "text_link", "offset": 1, "length": 3, "url": "https://news.example"}],
        limit=3,
    )

    assert [part.text for part in parts] == ["A😀", "BC"]
    assert parts[0].entities == (
        {"type": "text_link", "url": "https://news.example", "offset": 1, "length": 2},
    )
    assert parts[1].entities == (
        {"type": "text_link", "url": "https://news.example", "offset": 0, "length": 1},
    )
    with pytest.raises(ValueError):
        split_telegram_message("A😀BC", [{"type": "bold", "offset": 2, "length": 1}], limit=3)
    with pytest.raises(ValueError):
        split_telegram_message(
            "source",
            [{"type": "text_link", "offset": 0, "length": 2, "url": "javascript:alert(1)"}],
            limit=3,
        )


def test_source_and_configured_website_urls_are_validated() -> None:
    assert safe_http_url("https://news.example/story") == "https://news.example/story"
    assert safe_http_url("javascript:alert(1)") is None
    assert safe_http_url("https://user:secret@news.example/story") is None
    assert safe_http_url("/evidence/tr_1") is None
    assert safe_web_base_url("http://localhost:5173/") == "http://localhost:5173"
    assert safe_web_base_url("http://evil.example") is None
    assert safe_web_base_url("https://user:secret@app.example") is None


def test_telegram_sources_and_evidence_links_must_be_public_https_urls() -> None:
    assert safe_public_source_url("https://news.example/story") == "https://news.example/story"
    assert safe_public_source_url("http://news.example/story") is None
    assert safe_public_source_url("https://localhost/private") is None
    assert safe_public_source_url("https://127.0.0.1/private") is None
    assert safe_public_source_url("https://news.example/story?access_token=secret") is None
    assert safe_public_source_url("https://news.example/story#client-state") == (
        "https://news.example/story"
    )

    rendered = render_answer(
        {
            "trace_id": "tr_public_12",
            "status": "success",
            "answer": "Nguồn [nội bộ](https://localhost/admin) và "
            "https://news.example/story?token=secret",
            "claims": [
                {
                    "statement": "Bằng chứng",
                    "source_url": "https://127.0.0.1/admin",
                    "evidence": [
                        {"source": "private", "url": "https://internal.local/quote"}
                    ],
                }
            ],
        },
        web_base_url=WEB,
    )
    text = "".join(rendered.parts)
    assert "localhost" not in text
    assert "127.0.0.1" not in text
    assert "internal.local" not in text
    assert "token=secret" not in text
    assert "https://news.example/story" not in text
    assert "https://app.trungai.io.vn/evidence/tr_public_12" in (rendered.evidence_url or "")
    assert render_answer(
        {"trace_id": "tr_public_12", "answer": "OK"}, web_base_url="http://localhost:8000"
    ).evidence_url is None


def test_keyboard_uses_real_evidence_route_and_static_short_callbacks() -> None:
    rendered = render_answer(
        {"trace_id": "tr_safe_8", "answer": "Đã xong.", "status": "success"},
        web_base_url=WEB,
    )
    keyboard = rendered.reply_markup["inline_keyboard"]
    flat = [button for row in keyboard for button in row]
    callbacks = [button["callback_data"] for button in flat if "callback_data" in button]

    assert rendered.evidence_url == "https://app.trungai.io.vn/evidence/tr_safe_8"
    assert any(button.get("url") == rendered.evidence_url for button in flat)
    assert all(0 < len(value.encode("utf-8")) <= 64 for value in callbacks)
    assert [parse_callback_data(value) for value in callbacks] == ["menu"]


def test_malicious_trace_or_base_url_cannot_create_external_evidence_button() -> None:
    rendered = render_answer(
        {"trace_id": "../private", "answer": "Kết quả.", "status": "success"},
        web_base_url="http://evil.example",
    )

    assert rendered.evidence_url is None
    buttons = [button for row in rendered.reply_markup["inline_keyboard"] for button in row]
    assert not any("url" in button for button in buttons)
    assert all("callback_data" in button for button in buttons)


def test_warning_mapping_and_status_survive_plain_text_rendering() -> None:
    text = format_query_response(
        {
            "status": "insufficient_evidence",
            "answer": "Chưa đủ bằng chứng cho truy vấn.",
            "warnings": ["no_citable_news_evidence", "unknown_internal_warning"],
        }
    )

    assert "Trạng thái: Chưa đủ bằng chứng" in text
    assert "Chưa có tin phù hợp với nguồn và thời điểm để dẫn chứng." in text
    assert "unknown_internal_warning" not in text


def test_history_persistence_warnings_explain_lost_reopen_or_followup_context() -> None:
    text = format_query_response(
        {
            "status": "success",
            "answer": "Câu trả lời đã hoàn tất.",
            "warnings": ["history_trace_unavailable", "history_persistence_unavailable"],
        }
    )

    assert "Phiên bằng chứng chưa được gắn với lịch sử hội thoại." in text
    assert "Không lưu được lượt này vào lịch sử; câu hỏi sau có thể thiếu ngữ cảnh." in text
    assert "history_persistence_unavailable" not in text


def test_partial_status_keeps_result_status_without_processing_diagnostics() -> None:
    text = format_query_response(
        {
            "status": "partial",
            "answer": "Tổng hợp dựa trên bằng chứng hiện có.",
            "warnings": ["news_final_synthesis_rules", "news_final_synthesis_unavailable"],
        }
    )

    assert "Trạng thái: Kết quả một phần" in text
    assert "LLM" not in text
    assert "tổng hợp dự phòng theo quy tắc" not in text
    assert "Lưu ý:" not in text
    assert "news_final_synthesis" not in text


@pytest.mark.parametrize("marker", [
    "news_final_synthesis_rules",
    "news_final_synthesis_llm",
    "news_final_synthesis_unavailable",
    "news_final_synthesis_rejected",
    "news_synthesis_budget",
    "news_synthesis_cache_hit",
    "news_synthesis_cache_unavailable",
    "news_semantic_model_unavailable_using_bm25",
    "news_llm_ranking_unavailable_using_saved_evidence",
    "news_synthesis_rejected_coverage",
    "news_synthesis_rejected_semantic_review",
])
def test_news_processing_markers_do_not_create_generic_warnings_or_change_trace(marker) -> None:
    payload = {
        "trace_id": "tr_notice_check", "status": "success",
        "answer": "Doanh nghiệp đã công bố phương án cổ tức.", "warnings": [marker],
    }

    rendered = render_answer(payload, web_base_url=WEB)
    text = "\n".join(rendered.parts)

    assert "Doanh nghiệp đã công bố phương án cổ tức." in text
    assert "Lưu ý:" not in text
    assert "Một nguồn hoặc bước xử lý" not in text
    assert payload["warnings"] == [marker]
    assert rendered.evidence_url == WEB + "/evidence/tr_notice_check"


def test_material_news_limits_survive_alongside_hidden_processing_markers() -> None:
    payload = {
        "status": "partial", "answer": "Nguồn xác nhận kế hoạch, chưa xác nhận đã chi trả.",
        "warnings": [
            "news_final_synthesis_rules", "news_final_synthesis_rejected",
            "news_synthesis_rejected_numbers", "news_synthesis_cache_unavailable",
            "news_discovery_unavailable", "news_source_conflict_detected",
            "news_answer_coverage_incomplete", "quote_may_be_stale",
        ],
    }

    text = format_query_response(payload)

    assert "Tạm chưa cập nhật được tin mới" in text
    assert "Một số nguồn có thông tin mâu thuẫn." in text
    assert "Nguồn đã kiểm mới xác nhận được một phần câu hỏi." in text
    assert "Báo giá có thể cũ." in text
    assert "Trạng thái: Kết quả một phần" in text
    assert "quy tắc" not in text
    assert "Một nguồn hoặc bước xử lý" not in text


def _supported_news_payload(answer, warnings):
    return {
        "trace_id": "tr_supported_news", "status": "success",
        "answer": answer, "dataset_snapshot_id": "news-verified", "warnings": warnings,
        "claims": [{
            "claim_type": "fact", "statement": "Cổ tức là 1.000 đồng/cổ phiếu.",
            "support_status": "reported", "source_url": "https://news.example/dividend",
            "evidence": [{"quote": "Cổ tức là 1.000 đồng/cổ phiếu.",
                          "url": "https://news.example/dividend"}],
        }],
    }


@pytest.mark.parametrize("warning", [
    "RSS discovery failed for Vietstock.",
    "RSS discovery failed for Another publisher.",
    "SearxNG discovery failed for official sources.",
    "Article retrieval failed for cafef: ReadTimeout.",
    "publication_time_unknown_excluded",
    "news_window_expanded_to_30_days",
    "news_discovery_unavailable",
])
def test_supported_news_keeps_ancillary_source_diagnostics_only_in_trace(warning):
    payload = _supported_news_payload("Cổ tức năm 2024 là 1.000 đồng/cổ phiếu.", [warning])

    rendered = render_answer(payload, web_base_url=WEB)
    text = "\n".join(rendered.parts)

    assert "1.000 đồng/cổ phiếu" in text
    assert "Lưu ý:" not in text
    assert "RSS" not in text
    assert "Một nguồn hoặc bước xử lý" not in text
    assert payload["warnings"] == [warning]
    assert rendered.evidence_url == WEB + "/evidence/tr_supported_news"


def test_current_news_keeps_precise_freshness_gap_without_repeating_warning():
    notice = "Chưa cập nhật được tin trong 48 giờ; hiện chỉ có tin đã lưu."
    payload = _supported_news_payload(notice + "\n\nNguồn đã lưu ghi cổ tức 1.000 đồng/cổ.", [
        "news_discovery_unavailable", "RSS discovery failed for Vietstock.",
    ])
    payload["status"] = "partial"

    text = format_query_response(payload)

    assert text.count(notice) == 1
    assert "Tạm chưa cập nhật được tin mới" not in text
    assert "Lưu ý:" not in text
    assert "Trạng thái: Kết quả một phần" in text


def test_missing_payment_confirmation_and_source_conflict_stay_visible():
    payload = _supported_news_payload(
        "Nguồn xác nhận lịch thanh toán, chưa xác nhận đã chi trả.",
        ["RSS discovery failed for Vietstock.", "news_source_conflict_detected",
         "news_answer_coverage_incomplete", "unknown_material_warning"],
    )

    text = format_query_response(payload)

    assert "chưa xác nhận đã chi trả" in text
    assert "Một số nguồn có thông tin mâu thuẫn." in text
    assert "Nguồn đã kiểm mới xác nhận được một phần câu hỏi." in text
    assert "Một nguồn hoặc bước xử lý còn hạn chế" in text
    assert "RSS" not in text


def test_unreadable_sources_without_news_evidence_do_not_become_empty_success():
    payload = {
        "status": "insufficient_evidence", "answer": "Chưa tìm thấy bài đủ căn cứ.",
        "claims": [], "warnings": ["RSS discovery failed for Vietstock.",
                                  "SearxNG discovery failed for official sources."],
    }

    text = format_query_response(payload)

    assert "Trạng thái: Chưa đủ bằng chứng" in text
    assert text.count("Chưa đọc được một số nguồn cập nhật trong lượt này.") == 1
    assert "Một nguồn hoặc bước xử lý" not in text
    assert "RSS" not in text


def test_market_evidence_does_not_hide_missing_news_sources_or_stale_prices():
    payload = {
        "status": "partial", "answer": "Giá đã lưu là 49.400 đồng.",
        "claims": [{"claim_type": "market_metric", "source_url": "https://ssi.com.vn/market"}],
        "warnings": ["news_discovery_unavailable", "quote_may_be_stale"],
    }

    text = format_query_response(payload)

    assert "Tạm chưa cập nhật được tin mới" in text
    assert "Báo giá có thể cũ." in text


@pytest.mark.parametrize("notice", [
    "Chưa cập nhật được tin trong 48 giờ; hiện chỉ có tin đã lưu.",
    "Chưa kiểm tra đầy đủ tin trong 48 giờ qua; kết quả dựa trên các nguồn đã đọc.",
])
def test_shortened_long_news_preserves_freshness_gap_in_continuation_notice(notice):
    payload = _supported_news_payload("Thông tin đã lưu. " * 150 + "\n\n" + notice,
                                      ["news_discovery_unavailable"])

    rendered = render_answer(payload, web_base_url=WEB, limit=450, max_messages=2)

    assert rendered.omitted_supplementary_details
    assert notice in rendered.parts[-1]
    assert "Mở bản đầy đủ" in rendered.parts[-1]
