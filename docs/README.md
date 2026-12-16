# Tài liệu Astro Fi

Để xem hệ thống xử lý câu hỏi như thế nào, bắt đầu từ [sơ đồ kiến trúc](architecture/system-architecture.png) và [luồng điều phối Chat](runbooks/chat-orchestrator.md).

## Cài đặt và vận hành

| Mục đích | Tài liệu |
| --- | --- |
| Chạy thử trên Windows bằng gói dữ liệu của nhóm | [Cài mới hoặc cập nhật bản demo](installation/AI_SETUP_GUIDE.md) · [Hướng dẫn cho AI](installation/PROMPT_FOR_AI.md) |
| Tự cấu hình dịch vụ | [README của dự án](../README.md) · [Docker Compose](../infra/compose/README.md) |
| Đọc mã nguồn | [Cấu trúc thư mục](architecture/repository-structure.md) · [API](../backend/app/api/v1/README.md) |
| Theo dõi việc nạp dữ liệu | [Trang quản trị](runbooks/admin-console.md) · [Các hướng dẫn vận hành](runbooks/) |

## Tra cứu theo chức năng

| Chức năng | Tài liệu |
| --- | --- |
| Thị trường | [Đồng bộ dữ liệu SSI](../backend/scripts/market_parquet/README.md) · [Truy vấn bằng SQL](runbooks/market-text-to-sql.md) |
| Tin tức | [Lưu trữ bài báo](news-storage.md) · [Tìm tin và kiểm tra nguồn](news-agent.md) |
| Báo cáo tài chính | [Quy trình thu thập PDF](planning/ke_hoach_etl_bctc_cafef.md) · [Kế hoạch chạy định kỳ](planning/ke_hoach_van_hanh_etl_bctc_dinh_ky.md) |
| Danh mục | [Kết nối SSI](runbooks/ssi-market-portfolio.md) · [Phân tích danh mục](runbooks/portfolio-analysis.md) |
| Tài khoản và Telegram | [Tài khoản](runbooks/astrofi-accounts.md) · [Telegram](runbooks/telegram-bot.md) |

## Hồ sơ theo phiên bản

Các [kế hoạch](planning/), [nghiên cứu](research/), [bản thiết kế](design/) và [biên bản nghiệm thu](https://github.com/trungtada123/KLTN/tree/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance) ghi lại từng giai đoạn. Khi trích dẫn kết quả, hãy kiểm tra ngày, phiên bản và cấu hình đi kèm. Khi cài mới, dùng hướng dẫn ở đầu trang.

Các quyết định kiến trúc được lưu trong [hồ sơ kiến trúc chung](architecture/adr/) và [hồ sơ dữ liệu thị trường](adr/).
