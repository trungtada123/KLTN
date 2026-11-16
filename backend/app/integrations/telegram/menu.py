"""Native Telegram navigation and the command picker."""

COMMANDS = (
    ("start", "Mở menu Astro Fi"),
    ("menu", "Chọn chức năng"),
    ("ask", "Hỏi AI bằng tiếng Việt"),
    ("bctc", "Hỏi báo cáo tài chính và mở nguồn PDF"),
    ("news", "Tin tức theo mã hoặc câu hỏi"),
    ("price", "Giá SSI đã lưu, kèm thời điểm"),
    ("chart", "Mở biểu đồ theo mã và khoảng thời gian"),
    ("history", "Lịch sử giá của một mã"),
    ("compare", "So sánh từ hai mã cổ phiếu"),
    ("technical", "Chỉ báo kỹ thuật đang có"),
    ("watch", "Thêm, xem hoặc bỏ mã theo dõi"),
    ("new", "Bắt đầu cuộc trò chuyện mới"),
    ("cancel", "Hủy câu hỏi đang xử lý"),
    ("status", "Kiểm tra trạng thái nguồn"),
    ("help", "Hướng dẫn sử dụng"),
)

SECTIONS = {
    "ask": (
        "Hỏi AI",
        "Gõ câu hỏi bằng tiếng Việt. Ví dụ “FPT có tin gì mới và giá phiên gần nhất thế nào?” "
        "Bạn có thể hỏi tiếp trong cùng cuộc trò chuyện.",
    ),
    "financial": (
        "Báo cáo tài chính",
        "Gõ tên doanh nghiệp, kỳ và điều bạn muốn biết. Ví dụ “Theo BCTC hợp nhất PMS quý "
        "III/2026, công ty được cấp đăng ký doanh nghiệp lần đầu ngày nào?” "
        "Hoặc dùng /bctc cùng câu hỏi. Sau kết quả, chọn PDF nguồn để xem báo cáo.",
    ),
    "market": (
        "Thị trường",
        "Ví dụ /price FPT, /history FPT 1y (giá đóng cửa), /compare FPT VCB, /technical FPT. "
        "Dùng /chart FPT 3m để mở biểu đồ ba tháng. Giá giữ thời điểm và nguồn dữ liệu.",
    ),
    "news": (
        "Tin tức",
        "Dùng /news FPT để hỏi tin mới, /news saved FPT để xem bài đã lưu theo mã. "
        "Bạn cũng có thể hỏi một chủ đề và khoảng thời gian bằng câu tự nhiên.",
    ),
    "watch": (
        "Theo dõi",
        "Dùng /watch FPT để thêm mã, /watch để xem danh sách, /watch remove FPT để bỏ mã. "
        "Danh sách được lưu riêng cho bạn. Thông báo tự động sẽ được bổ sung sau.",
    ),
    "help": (
        "Trợ giúp",
        "Gõ / để xem các lệnh hoặc gửi câu hỏi trực tiếp. Dùng /cancel khi cần hủy lượt đang "
        "xử lý, /new để bắt đầu cuộc trò chuyện mới, /status để xem trạng thái nguồn. "
        "Danh mục SSI xem trên web Astro Fi. Khóa API và OTP được nhập ở trang Kết nối.",
    ),
    "price": ("Giá cổ phiếu", "Gửi /price FPT để đọc giá SSI đã lưu cùng thời điểm của giá."),
    "chart": ("Biểu đồ", "Gửi /chart FPT để mở biểu đồ. Có thể chọn kỳ bằng /chart FPT 3m."),
    "compare": ("So sánh", "Gửi /compare FPT VCB hoặc hỏi tự nhiên về các mã và kỳ cần so sánh."),
}


def menu_content(web_url: str, section: str | None = None) -> tuple[str, dict]:
    if section in SECTIONS:
        title, content = SECTIONS[section]
        rows = [[{"text": "Quay lại menu", "callback_data": "astro:menu"}]]
        if section == "market":
            rows.insert(0, [{"text": SECTIONS[key][0], "callback_data": "astro:" + key}
                            for key in ("price", "chart", "compare")])
        return f"{title}\n\n{content}", {"inline_keyboard": rows}
    rows = [
        [{"text": SECTIONS[key][0], "callback_data": "astro:" + key} for key in pair]
        for pair in (("ask", "financial"), ("market", "news"), ("watch", "help"))
    ]
    rows.append([{"text": "Mở Astro Fi", "url": web_url + "/chat"}])
    return (
        "Astro Fi\n\nChọn chức năng hoặc gửi câu hỏi trực tiếp bằng tiếng Việt.",
        {"inline_keyboard": rows},
    )
