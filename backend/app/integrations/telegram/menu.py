"""Native Telegram navigation and the command picker."""

from .icons import icon_label

COMMANDS = (
    ("start", "Mở menu Astro Fi"),
    ("new", "Bắt đầu cuộc trò chuyện mới"),
)

SECTIONS = {
    "ask": (
        "Hỏi AI",
        "Gõ câu hỏi bằng tiếng Việt. Ví dụ “FPT có tin gì mới và giá phiên gần nhất thế nào?” "
        "Bạn có thể hỏi tiếp trong cùng cuộc trò chuyện.",
    ),
    "financial": (
        "Báo cáo tài chính",
        "Gõ câu hỏi cùng công ty và kỳ báo cáo. Ví dụ: “Tiền của công ty mẹ FPT cuối tháng "
        "6/2026 là bao nhiêu?” Sau câu trả lời, bấm xem nguồn ngay trong chat.",
    ),
    "market": (
        "Thị trường",
        "Ví dụ /price FPT, /history FPT 1y (giá đóng cửa), /compare FPT VCB, /technical FPT. "
        "Dùng /chart FPT 3m để mở biểu đồ ba tháng. Giá giữ thời điểm và nguồn dữ liệu.",
    ),
    "news": (
        "Tin tức",
        "Chọn nguồn để xem tin theo mã, hoặc gõ câu hỏi ngay trong chat.",
    ),
    "watch": (
        "Theo dõi",
        "Dùng /watch FPT để thêm mã, /watch để xem danh sách, /watch remove FPT để bỏ mã. "
        "Danh sách được lưu riêng cho bạn. Thông báo tự động sẽ được bổ sung sau.",
    ),
    "help": (
        "Trợ giúp",
        "Chọn chức năng rồi trả lời câu hỏi tiếp theo, hoặc gõ câu hỏi tự nhiên. "
        "Ví dụ bấm Giá phiên gần nhất rồi gửi FPT. "
        "Dùng /cancel để hủy, /new để bắt đầu lại. "
        "Lệnh nâng cao: /history FPT 1y, /compare FPT VCB, /technical FPT, "
        "/watch FPT, /news saved FPT và /portfolio.",
    ),
    "portfolio": (
        icon_label("portfolio", "Danh mục SSI"),
        "Mở Danh mục trên Astro Fi và đăng nhập tài khoản của bạn. "
        "Nếu chưa kết nối SSI, nhập API Key và API Secret tại trang Kết nối SSI. "
        "Nhập OTP trên trang đó khi SSI yêu cầu. Dùng /portfolio_news để xem tin về các mã đang giữ.",
    ),
    "price": ("Giá phiên gần nhất", "Bạn muốn xem giá mã nào? Gửi mã, ví dụ FPT."),
    "chart": ("Biểu đồ", "Bạn muốn xem biểu đồ mã nào? Gửi FPT hoặc FPT 3m."),
    "compare": ("So sánh", "Bạn muốn so sánh những mã nào? Gửi hai mã, ví dụ FPT VCB."),
    "more": ("Tính năng khác", "Xem danh mục SSI, theo dõi mã, so sánh hoặc xem hướng dẫn."),
}


def menu_content(web_url: str, section: str | None = None, *, offer_portfolio_link: bool = False) -> tuple[str, dict]:
    if section in SECTIONS:
        title, content = SECTIONS[section]
        rows = [[{"text": "Quay lại menu", "callback_data": "astro:menu"}]]
        if section == "financial":
            rows.insert(0, [{"text": "Xem báo cáo đang có", "callback_data": "astro:reports"}])
        if section == "news":
            rows.insert(0, [
                {"text": "Xem tin đã lưu", "callback_data": "astro:news_saved"},
                {"text": "Tìm trên web", "callback_data": "astro:news_live"},
            ])
        if section == "portfolio":
            rows[:0] = [
                [{"text": "Mở danh mục", "url": web_url + "/portfolio"}],
                [{"text": "Kết nối SSI", "url": web_url + "/connections"}],
            ]
            if offer_portfolio_link:
                content = "Liên kết tài khoản Astro Fi một lần để xem tóm tắt Danh mục Cash trong chat riêng."
                rows.insert(0, [{"text": "Liên kết tài khoản Astro Fi", "callback_data": "astro:portfolio_link"}])
        if section in {"market", "more"}:
            rows = [
                [{"text": SECTIONS[key][0], "callback_data": "astro:" + key} for key in pair]
                for pair in (("watch", "compare"), ("ask", "help"))
            ] + [
                [{"text": SECTIONS["portfolio"][0], "callback_data": "astro:portfolio"}],
                [{"text": "Cuộc trò chuyện mới", "callback_data": "astro:new_question"}],
                [{"text": "Mở Astro Fi", "url": web_url + "/chat"}],
                [{"text": "Quay lại menu", "callback_data": "astro:menu"}],
            ]
        return f"{title}\n\n{content}", {"inline_keyboard": rows}
    rows = [
        [{"text": SECTIONS[key][0], "callback_data": "astro:" + key} for key in pair]
        for pair in (("price", "chart"), ("financial", "news"))
    ]
    rows.append([{"text": "Tính năng khác", "callback_data": "astro:more"}])
    return (
        "Astro Fi\n\nBạn muốn xem gì? Chọn bên dưới hoặc gõ câu hỏi trực tiếp.",
        {"inline_keyboard": rows},
    )
