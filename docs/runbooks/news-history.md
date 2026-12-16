# Nạp lịch sử tin tức

Dùng [tệp mẫu](news-history.example.json) để chuẩn bị danh sách sự kiện. Mỗi mốc cần có ngày đăng, đoạn bằng chứng và hai dấu hiệu nhận diện sự kiện. Giữ riêng ngày đăng và ngày thu nhận.

Trong môi trường Python đã cấu hình cho [bản R2](../../scripts/financial-r2/README.md), chạy từ thư mục gốc của dự án. Dùng đường dẫn tuyệt đối vì công cụ đổi thư mục làm việc khi chạy.

```powershell
$manifest = (Resolve-Path ./docs/runbooks/news-history.example.json).Path
$output = Join-Path $HOME 'astrofi-news-history-check'
python ./backend/scripts/import_news_history.py --manifest $manifest --output $output
```

Lần chạy trên kiểm tra nguồn và ghi `receipt.json` trong thư mục kết quả. Chỉ thêm `--commit` sau khi kiểm tra biên nhận và xác nhận đúng cơ sở dữ liệu đích. Nếu không tải được bài gốc, ghi nhận thiếu nguồn. Không dùng đoạn giới thiệu của công cụ tìm kiếm thay cho bài gốc.
