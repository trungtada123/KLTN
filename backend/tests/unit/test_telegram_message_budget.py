from app.integrations.telegram.presentation import render_answer


def test_very_long_answer_has_bounded_messages_and_explicit_full_answer_link():
    result = render_answer(
        {
            "trace_id": "tr_public_news",
            "status": "partial",
            "answer": "Long financial analysis 🚀 with a citation.\n" * 2000,
            "warnings": ["no_citable_news_evidence"],
            "claims": [],
        },
        web_base_url="https://app.trungai.io.vn",
    )
    assert len(result.parts) == 4
    assert all(len(part.encode("utf-16-le")) // 2 <= 4096 for part in result.parts)
    assert "Mở bản đầy đủ" in result.parts[-1]
    assert "Kết quả một phần" in result.parts[-1]
    assert "Chưa có tin phù hợp" in result.parts[-1]
    assert result.evidence_url in result.parts[-1]


def test_cached_quote_displays_event_time_separately_from_capture_time():
    result = render_answer(
        {
            "answer": "Giá gần nhất đã lưu",
            "status": "success",
            "claims": [
                {
                    "ticker": "FPT",
                    "metric": "latest_price",
                    "value": 80500,
                    "event_at": "2026-10-02T07:00:00Z",
                    "available_at": "2026-10-05T02:00:00Z",
                    "source": "ssi-fcdata",
                    "support_status": "supported",
                }
            ],
        }
    )
    text = "".join(result.parts)
    assert "02/10/2026 14:00" in text
    assert "05/10/2026 09:00" in text
    assert "Thời điểm giá/sự kiện" in text
