# Đóng góp cho Astro Fi

Tạo nhánh riêng từ `main` cho từng thay đổi. Khi mở pull request, mô tả phạm vi, cách kiểm thử và cách khôi phục nếu thay đổi ảnh hưởng đến dữ liệu hoặc triển khai. Xem [CODEOWNERS](CODEOWNERS) để biết người phụ trách từng phần.

## Khi sửa mã nguồn

- Giữ logic nghiệp vụ trong tầng ứng dụng hoặc miền. Các mô-đun trao đổi qua giao diện đã khai báo. Frontend gọi API qua `frontend/src/api`.
- Khi đổi cấu trúc yêu cầu hoặc phản hồi, cập nhật [đặc tả API](contracts/README.md) cùng backend và frontend. Ghi lại quyết định kiến trúc quan trọng trong [ADR](docs/architecture/adr/).
- Khi đổi cấu trúc cơ sở dữ liệu, tạo migration Alembic. Giữ nguyên các phiên bản dữ liệu đã công bố.
- Không đưa khóa API, tệp `.env` hoặc dữ liệu riêng lên Git. Lưu kết quả chạy cục bộ trong `artifacts/` hoặc `experiments/runs/`. Khi công bố kết quả, lưu kèm danh mục dữ liệu, mã commit, phiên bản mô hình và prompt, seed và mã kiểm tra toàn vẹn.

## Kiểm tra trước khi gửi

Chạy các lệnh kiểm tra tương ứng với phần đã sửa theo [README](README.md). Xem [hướng dẫn kiểm thử](scripts/qa/README.md) và [cấu hình CI](.github/workflows/ci.yml) để đối chiếu môi trường.

Dùng dữ liệu mẫu nhỏ có quyền chia sẻ, chẳng hạn [bộ câu hỏi News](data/evaluation/news/). Kiểm thử đơn vị nên chạy được khi chưa cấu hình khóa API.
