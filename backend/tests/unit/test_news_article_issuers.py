from app.contexts.news.application.article_issuers import article_tickers, reconcile_article_tickers
from app.contexts.news.application.evidence_coverage import (
    matching_excerpt_details,
    matching_news_answer_targets,
    requested_excerpt_details,
)
from app.contexts.news.application.planner import resolve_tickers


def test_category_question_prefers_an_explicit_list_over_a_currency_amount():
    details = requested_excerpt_details("Doanh nghiệp được vinh danh ở những hạng mục nào?")
    assert details == ("category",)
    assert matching_excerpt_details(
        details, "Các giải thưởng gồm: báo cáo chất lượng, quản trị và công bố thông tin."
    ) == {"category"}
    assert not matching_excerpt_details(details, "Doanh nghiệp đã huy động 2,2 tỷ USD.")
    assert requested_excerpt_details("Khoản phát hành có giá trị bao nhiêu?") == ("amount",)
    assert requested_excerpt_details("Công ty nhận bao nhiêu hạng mục giải thưởng?") == ("amount",)


def test_issuer_mentioned_only_in_career_background_does_not_become_article_tag():
    title = "Ngân hàng công bố thay đổi nhân sự"
    body = (
        "LPBank (mã chứng khoán LPB) bổ nhiệm Phó Tổng Giám đốc mới. "
        "Trước đó, bà có 16 năm làm việc tại Chứng khoán VNDirect. "
        "Ngân hàng đưa ra mục tiêu doanh thu 1.500 tỷ VND."
    )
    assert resolve_tickers("tin mới về LPBank") == ["LPB"]
    assert article_tickers(title, body) == ["LPB"]
    assert reconcile_article_tickers(title, body, ["VND"]) == ["LPB"]
    assert article_tickers(title, body + " LPBank ký hợp tác với VNDirect.") == ["LPB", "VND"]
    assert reconcile_article_tickers(title, "LPBank cập nhật chiến lược.", ["SSI"]) == ["SSI", "LPB"]


def test_currency_and_location_mentions_do_not_become_stock_tags():
    assert not article_tickers("", "Ngân hàng đổi vốn USD sang VND để đáp ứng nhu cầu VND.")
    assert not article_tickers("Hợp tác sản xuất", "TP HCMĐoàn doanh nghiệp đến tham quan.")
    assert not article_tickers("", "Xem thêm - 21-11-2026TP.HCM mời nhà đầu tư.")
    assert article_tickers("", "Ở TP.HCM cổ phiếu HCM được Chứng khoán HCM công bố.") == ["HCM"]
    forex = "Tỷ giá USD/VND tăng. Chi phí vay VND và nhu cầu thanh khoản VND cùng tăng."
    assert not article_tickers("Bản tin tỷ giá", forex)
    assert article_tickers("", forex + " Cổ phiếu VND thu hút nhà đầu tư.") == ["VND"]


def test_appointment_passage_matches_the_requested_role():
    question = "Ngân hàng bổ nhiệm ai làm Phó Tổng Giám đốc?"
    targets = ("appointment",)
    correct = "Ngân hàng bổ nhiệm bà Nguyễn Minh, hiện là thành viên ban điều hành, giữ chức Phó Tổng Giám đốc."
    old = "Tháng trước, ngân hàng giao ông Quốc Nam giữ chức Quyền Tổng Giám đốc."
    assert matching_news_answer_targets(targets, correct, question=question) == {"appointment"}
    assert not matching_news_answer_targets(targets, old, question=question)
