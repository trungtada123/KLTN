# Đồng bộ kho News

## Phạm vi

RSS và Live Discovery vẫn ghi phiên bản bất biến vào PostgreSQL và giữ artifact theo chính sách hiện hành. Chat tiếp tục đọc kho cũ ngay cả khi worker chưa lập chỉ mục. Worker quét các phiên bản đã commit theo lô, kể cả dữ liệu có từ trước migration. Lịch thu RSS được giữ nguyên.

Mỗi phiên bản có một hàng news_sync cho từng phiên bản mô hình và cách chia đoạn. Worker ghi văn bản UTF-8 cùng JSON nguồn vào SeaweedFS, đọc lại và kiểm SHA-256 trước khi ghi stored_at. Chỉ lưu phần text đã được phép giữ trong source_documents. Bài báo lưu trích đoạn tối đa 2.000 ký tự. Nguồn sơ cấp được phép lưu toàn văn giữ nguyên phần đã thu. Không tự tải lại bài cũ. Với bản cũ thiếu tác giả hoặc URL ban đầu, hai trường này để trống. Dùng left(text, 280) để tạo mô tả ngắn khi cần.

Worker mã hóa tiêu đề kèm đoạn mở đầu và từng đoạn bằng BAAI/bge-m3. Đoạn có tối đa 1.000 ký tự, ưu tiên ranh giới câu và có thể lặp lại câu cuối dài tối đa 180 ký tự. Vị trí ký tự tính trên phần văn bản được giữ, đầu bao gồm và cuối loại trừ. Mỗi điểm Qdrant có 1.024 chiều và định danh xác định theo phiên bản, loại điểm, thứ tự đoạn và cấu hình mô hình. Nếu chỉ đổi metadata, worker có thể dùng vector của phiên bản cùng URL, cùng hash văn bản và cùng mô hình sau khi kiểm tra hash đầu vào và vector. Worker đọc lại vector cùng payload trước khi ghi indexed_at. Thời điểm xuất bản và khả dụng không đổi.

## Khởi động Compose

1. Chuẩn bị cấu hình theo [hướng dẫn stack](../infra/compose/README.md), gồm overlay RSS và News. Dùng Docker Compose hỗ trợ additional_contexts. Tạo hai giá trị ngẫu nhiên riêng cho NEWS_S3_ACCESS_KEY và NEWS_S3_SECRET_KEY trong .env.stack nội bộ.
2. Nối thêm `,infra/compose/docker-compose.news-sync.yml` vào cuối COMPOSE_FILE. Nếu chưa có Qdrant, nối thêm `,infra/compose/docker-compose.news-vector.yml`. Nếu đã có Qdrant chung mạng, chỉ đặt NEWS_VECTOR_URL tới dịch vụ đó và NEWS_VECTOR_KEY khi cần. Mỗi kho PostgreSQL độc lập cần tên bucket và collection riêng để tách dấu thời gian thu thập. Dùng collection có tiền tố news_. Không dùng collection BCTC. Không cần công khai cổng S3 hoặc vector.
3. Lần đầu worker tải snapshot 5617a9f61b028005a4858fdac845db406aefb181 vào volume news_models. Trên Docker Desktop cho Windows, ưu tiên volume Docker riêng để tránh lỗi đọc tệp trọng số lớn qua thư mục chia sẻ. Nếu máy đã có snapshot BCTC trên bộ nhớ tương thích thì đặt NEWS_MODEL_DOWNLOAD=false, NEWS_MODEL_CACHE_TYPE=bind, NEWS_MODEL_READ_ONLY=true và NEWS_MODEL_CACHE_SOURCE trỏ tới thư mục chứa models--BAAI--bge-m3. Khi cache đã đủ tệp, worker không cần gọi Hugging Face khi khởi động lại. Worker có tiến trình riêng, vẫn cần RAM riêng. Kiểm tra cả bộ nhớ khả dụng của Docker, bộ nhớ ảo Windows và dung lượng ổ chứa Docker trước khi bật.
4. Sao lưu PostgreSQL trước khi nâng cấp. Trong thư mục gốc chạy trên môi trường triển khai đã chọn.

```sh
docker compose --env-file .env.stack config --quiet
docker compose --env-file .env.stack build api news-sync
docker compose --env-file .env.stack up -d
docker compose --env-file .env.stack logs --tail 30 news-sync
docker compose --env-file .env.stack exec news-sync python -m scripts.news_sync status
```

market-init chạy alembic upgrade head trước API và worker. Migration 0026_news_sync chỉ bổ sung metadata và bảng trạng thái. Worker khởi tạo bucket và collection. Khi kiểm tra cấu hình và thực hiện nâng cấp, dùng cùng image backend mới cho API, RSS và migration.

## Kiểm chứng và phục hồi

So sánh versions với object_ready và complete, đợi pending, leased và retry về 0. Số điểm mong đợi cho cấu hình hiện tại là complete + chunks khi không có công việc dở dang. Lệnh probe chỉ để kiểm tra bằng vector và nạp một phiên bản model vào bộ nhớ. Để tránh nạp hai lần, dừng worker rồi chạy thử và khởi động lại.

```sh
docker compose --env-file .env.stack stop news-sync
docker compose --env-file .env.stack run --rm --no-deps news-sync probe --query "ứng dụng AI trong kiểm tra chứng từ"
docker compose --env-file .env.stack start news-sync
```

Mỗi lần nhận việc có thời hạn 600 giây, được gia hạn trước mỗi lô vector. Công việc bị ngắt được nhận lại sau khi hết hạn. Khi lỗi, worker chờ từ 5 giây tới tối đa một giờ, ghi loại lỗi và chuyển sang bài khác. Kiểm tra lại định kỳ theo NEWS_AUDIT_SECONDS. Nếu thiếu đối tượng hoặc điểm, worker bổ sung từ dữ liệu đã giữ. Nếu đối tượng khác SHA, giữ nguyên và báo lỗi để kiểm tra. Đổi bucket hoặc collection cần đợi đối soát hoặc rút ngắn khoảng kiểm tra tạm thời. Tránh thay đổi quyền lưu nội dung khi khôi phục.

Để ngừng đồng bộ, dừng news-sync và bỏ các overlay vừa thêm. Giữ volume, bảng và hai cột mới để có thể chạy tiếp. Tránh down -v. Không hạ migration khi còn phiên bản API hoặc RSS mới đang chạy.
