# Tài liệu Astro Fi

Để xem hệ thống xử lý câu hỏi như thế nào, bắt đầu từ [sơ đồ kiến trúc](architecture/system-architecture.png) và [luồng điều phối Chat](runbooks/chat-orchestrator.md).

## Cài đặt và vận hành

| Mục đích | Tài liệu |
| --- | --- |
| Chạy thử trên Windows bằng gói dữ liệu của nhóm | [Cài mới hoặc cập nhật bản demo](installation/AI_SETUP_GUIDE.md) |
| Tự cấu hình dịch vụ | [README của dự án](../README.md) · [Docker Compose](../infra/compose/README.md) |
| Đọc mã nguồn | [Cấu trúc thư mục](architecture/repository-structure.md) · [API](../backend/app/api/v1/README.md) |
| Theo dõi việc nạp dữ liệu | [Trang quản trị](runbooks/admin-console.md) · [Các hướng dẫn vận hành](runbooks/) |

## Tra cứu theo chức năng

| Chức năng | Tài liệu |
| --- | --- |
| Thị trường | [Đồng bộ dữ liệu SSI](../backend/scripts/market_parquet/README.md) · [Truy vấn bằng SQL](runbooks/market-text-to-sql.md) |
| Tin tức | [Lưu trữ bài báo](news-storage.md) · [Tìm tin và kiểm tra nguồn](news-agent.md) · [Nạp lịch sử](runbooks/news-history.md) |
| Báo cáo tài chính | [Hỏi đáp và đối chiếu PDF](financial-report-demo.md) · [Quản lý dữ liệu](runbooks/admin-console.md) |
| Danh mục | [Kết nối SSI](runbooks/ssi-market-portfolio.md) · [Phân tích danh mục](runbooks/portfolio-analysis.md) |
| Tài khoản và Telegram | [Tài khoản](runbooks/astrofi-accounts.md) · [Telegram](runbooks/telegram-bot.md) |

Xem [các quyết định kiến trúc](architecture/adr/) để tìm hiểu lý do lựa chọn công nghệ và cách tổ chức hệ thống.
