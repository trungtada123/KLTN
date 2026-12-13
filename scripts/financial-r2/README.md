# Chạy bản tích hợp có Báo cáo tài chính R2

Các script chạy mã nguồn từ thư mục Git đang mở. Chat mặc định dùng cổng 5173, backend dùng cổng 8000. Backend Python 3.12 và worker Python 3.11 cùng chạy trong WSL để mở được cùng PDF và vùng nguồn. Frontend dùng Node trên Windows.

## Chuẩn bị từ bản clone

1. Dùng WSL2, `uv`, PostgreSQL riêng cho dự án, Node 24 và pnpm theo `package.json`. Chạy `pnpm install --frozen-lockfile` ở thư mục gốc trên Windows. Trong WSL, mở thư mục `backend` của bản clone và chạy `uv sync --locked --python 3.12 --extra news --extra dev`.
2. Tạo `.env` ở thư mục gốc từ `.env.example` hoặc nhận cấu hình riêng. Đổi `DATABASE_URL` để trỏ đến PostgreSQL của máy mình và khai báo thông tin dịch vụ cần dùng. Với dữ liệu giá SSI thật, đặt `SSI_LIVE_ENABLED=true` và cấp thông tin FCData. Tin đã lưu cần được nhập vào kho của máy nhận. Cơ sở dữ liệu mới bắt đầu với kho rỗng.
3. Trong WSL ở thư mục `backend`, chạy migration sau khi xác nhận `DATABASE_URL` trỏ đến database dự định dùng. Lệnh sau lấy URL từ cùng cấu hình với backend:

   ```bash
   .venv/bin/python -c 'from app.core.config import Settings; from alembic import command; from alembic.config import Config; cfg = Config("alembic.ini"); cfg.set_main_option("sqlalchemy.url", Settings().database_url.replace("%", "%%")); command.upgrade(cfg, "head")'
   ```

4. Nhận `KLTN_BCTC_R2_20261107.zip` và tệp `.sha256`, đối chiếu bằng `Get-FileHash -Algorithm SHA256`, rồi giải nén. Để cài thư viện worker, lấy công thức đã khóa từ catalog trong WSL, thay `/path/to/...` bằng đường dẫn thực:

   ```bash
   tar -xOzf /path/to/KLTN_BCTC_R2_20261107/worker/catalog.tar.gz integration/runtime-requirements.txt > /tmp/finagent-r2-requirements.txt
   uv venv --python 3.11 "$HOME/.local/share/finagent-r2/worker-venv"
   uv pip install --python "$HOME/.local/share/finagent-r2/worker-venv/bin/python" -r /tmp/finagent-r2-requirements.txt
   tar -xOzf /path/to/KLTN_BCTC_R2_20261107/worker/catalog.tar.gz integration/download_embedding_model.py > /tmp/finagent-r2-download-model.py
   "$HOME/.local/share/finagent-r2/worker-venv/bin/python" /tmp/finagent-r2-download-model.py --cache-dir "$HOME/.cache/finagent-r2/sentence_transformers" --download
   mkdir -p "$HOME/.cache/finagent-r2/tiktoken"
   TIKTOKEN_CACHE_DIR="$HOME/.cache/finagent-r2/tiktoken" "$HOME/.local/share/finagent-r2/worker-venv/bin/python" -c 'import tiktoken; tiktoken.get_encoding("cl100k_base")'
   ```

   Chọn bản Torch CPU/CUDA theo ghi chú trong công thức worker và máy nhận. Gói R2 chứa catalog và chỉ mục ô nguồn. Model BGE-M3 và tokenizer được chuẩn bị riêng theo các lệnh trên.
5. Trên Windows, tạo `scripts/financial-r2/local/machine.json` từ `machine.example.json`. Sửa tên distro, đường dẫn tuyệt đối Linux tới Python 3.12 của bản clone và đường dẫn tới thư mục gói R2 đã giải nén. Thư mục gói phải chứa `worker/`. Giữ `gemini_env: null` nếu dùng khóa từ `.env`. Dùng `home` riêng cho từng bản chạy để tách trạng thái và log. Nếu chỉ thử Thị trường/Tin tức bằng `-DisableFinancialReports`, có thể bỏ các đường dẫn dành riêng cho worker.

## Nạp dữ liệu cho database mới

Luồng market hiện tại tự khám phá toàn danh mục và nạp lịch sử khi API chạy ở
live/database với `MARKET_AUTO_ENABLED=true`. Dùng `Setup.ps1` và `Start.ps1`
ở gốc repository; xem [runbook toàn thị trường](../../docs/runbooks/full-market.md).
Lệnh pilot dưới đây chỉ dành cho kiểm tra phạm vi 5 mã riêng biệt:

```bash
.venv/bin/python -m app.workers --market --once --history-days 400 --tickers HPG FPT TCB ACB VCB
```

Lệnh cần thông tin SSI FCData hợp lệ và kết thúc sau lượt đồng bộ. Kiểm trạng thái `ready` và số phiên nhận được. Muốn tạo dữ liệu cho câu hỏi chỉ dùng kho tin, chạy một lượt lấy RSS:

```bash
.venv/bin/python -m app.workers --news --once
```

Kho mới chỉ có những bài thu được trên máy nhận. Nếu cần kiểm câu hỏi lịch sử cụ thể, dùng [hướng dẫn nạp dữ liệu tin lịch sử](../../docs/news-completion-20261108.md) và cấu hình đường dẫn theo bản clone.

## Khởi động và dừng

Nếu chạy luân phiên trên cổng mặc định, dừng đúng bản đang dùng cổng 8000/5173 bằng script dừng của bản đó. Với bản thử chạy song song, đặt `frontend_port` và `backend_port` riêng trong `machine.json`, ví dụ `15173` và `18000`. Đặt `home`, DB trong `.env` và thư mục ghi dữ liệu riêng cho bản thử. Nếu máy thiếu bộ nhớ BGE cho hai worker, chạy luân phiên. Launcher từ chối chiếm cổng của ứng dụng khác.

```powershell
& .\Start.ps1
```

Mở `http://127.0.0.1:5173/chat`, hoặc cổng `frontend_port` đã đặt. Launcher ở gốc chạy migration cho DB đã cấu hình và bật BCTC mặc định. Dùng `-DisableFinancialReports` trong ca chỉ chạy Thị trường/Tin tức. Khi DB đã đúng revision, `scripts/financial-r2/Start.ps1` cũng có thể khởi động trực tiếp web và API. Mặc định worker nạp model khi có câu hỏi BCTC đầu tiên. Có thể đặt `prewarm: true` trong `machine.json` khi máy có đủ bộ nhớ. Health check xác nhận web gọi được API. Câu hỏi có dữ liệu thật giúp kiểm tra Gemini và worker.

Trước khi đo với worker đã nạp mô hình, chạy `./scripts/financial-r2/Test-Ready.ps1 -ApiPort 8000 -MinimumDocuments 5` từ thư mục gốc cho bộ demo 5 PDF. Dùng cổng API và số tài liệu tương ứng nếu cấu hình khác. Lệnh chỉ đọc danh mục và đợi worker, không gửi câu hỏi. Nếu chạy trực tiếp qua ASGI, cần khởi chạy vòng đời ứng dụng hoặc gọi `reports.prewarm()` trên chính đối tượng phục vụ rồi kiểm tra `reports.catalog()["worker_startup"]`. Đo riêng lần khởi động nguội. Giữ nguyên giới hạn xử lý, ghi riêng lỗi giới hạn lượt gọi và lỗi trả lời.

Để dùng tìm tin mới trên máy này, khởi động thêm helper riêng (đã cài):

```powershell
& .\scripts\news-search\Start.ps1
```

Helper dùng SearxNG cùng commit với compose news, chạy riêng trong WSL cổng localhost8888; không yêu cầu Docker Desktop. Lần dựng máy khác cần `-Bootstrap` và dependencies theo [hướng dẫn helper](../news-search/README.md). Không chạy đồng thời helper và container cùng cổng8888. Dừng web không tự dừng helper; dùng `scripts/news-search/Stop.ps1` khi muốn dừng riêng. Câu hỏi “tin đã lưu” hoặc thời điểm lịch sử không chạy tìm kiếm bên ngoài; chế độ live vẫn có thể báo giới hạn nếu một nguồn lỗi.

```powershell
& .\scripts\financial-r2\Stop.ps1
```

Lệnh dừng chỉ dừng frontend/backend do chính launcher ghi nhận, gồm worker con trong nhóm process riêng của backend. Nó đợi cả worker thoát, không chỉ đợi API thoát; nếu cần buộc dừng thì kiểm lại các process đã xác minh trước khi gửi tín hiệu. Database được giữ. Nếu ID process đã được hệ điều hành dùng lại hoặc không còn đủ căn cứ sở hữu nhóm process, script báo cần kiểm tra và không gửi tín hiệu sang ứng dụng khác.

## Cấu hình và dữ liệu

- `.env` gốc cấp PostgreSQL, SSI, tin tức và LLM. Launcher đặt `QUERY_ROUTER_MODE=ai` và `MARKET_QUERY_ENGINE=text_to_sql` cho tiến trình web, giữ các chế độ nguồn thị trường, tin tức và model trong `.env`. Kho tin dạng UNC Windows được dịch sang đường dẫn Linux tương ứng trong tiến trình WSL.
- Cấu hình máy có thể đặt ở `scripts/financial-r2/local/machine.json`, dựa theo `machine.example.json`. Các đường dẫn Python/cache/assets trong JSON là đường dẫn Linux của WSL. File này chỉ chứa đường dẫn và lựa chọn công khai, không chứa API key/mật khẩu; thư mục `local` được Git bỏ qua.
- Lần đầu cần `worker` của gói `KLTN_BCTC_R2_20261107` tại đường dẫn `assets_release`. Bootstrap kiểm SHA-256 của đúng 7 assets đã đo, giải nén catalog có kiểm đường dẫn và manifest, rồi lưu ở `home` riêng. Các lần sau dùng bộ assets đã staged và xác minh lại, không cần dùng source ứng dụng trong gói exports.
- Launcher bật các cờ BCTC, `QUERY_MIXED_FINANCIAL_ENABLED` và `FINANCIAL_REPORTS_TARGETED_RETRY` theo chế độ BCTC. Exact index được kiểm bằng hash và đối chiếu manifest nguồn.
- Khóa BCTC lấy theo thứ tự: `FINANCIAL_REPORTS_GEMINI_API_KEY` đã cấu hình, file riêng được `gemini_env` trỏ tới, rồi khóa Gemini của Settings gốc. JSON và source không chứa khóa. Đặt `gemini_env: null` nếu muốn chỉ dùng khóa trong cấu hình gốc.
- Pool đã kích hoạt dùng ngân sách từng câu và quota project/model bền vững;
  worker không tự hết hạn sau 90 phút mở ứng dụng hoặc 100 lượt của phiên
  nghiên cứu. Phiên làm rõ của từng người dùng vẫn có thời hạn riêng.
- Adapter dịch vụ giữ nguyên source registry: khớp tên dòng khi người dùng
  lược chữ “của”, phân biệt hỏi cách xác định giá trị hợp lý với hỏi số tiền.
  Không thay model, Top5 hoặc số liệu trong nguồn. Runtime lưu phiên bản/hash
  adapter riêng ở `service-adapters.json`; các assets R2 đã đo không bị sửa.
- Hai chuỗi migration tài khoản và Thị trường cùng xuất phát từ `0016_market_query_scopes`. Revision `0021_merge_account_market` nối `0018_conversation_account_owner` và `0020_admin_console`. Dùng `alembic heads` của checkout để xác nhận revision cuối. Preflight kiểm kết nối và schema. Làm theo [runbook tài khoản](../../docs/runbooks/astrofi-accounts.md) để sao lưu, migration và kiểm quyền trước khi chuyển bản.
- Các virtualenv, model cache, assets đã staged, log riêng và credentials không được đóng vào commit. Máy khác cần dựng Python 3.12/3.11, dependencies backend/worker, Node và cache BGE theo gói bàn giao rồi đổi `machine.json`.

Worker dùng stdin/stdout nội bộ, không có cổng HTTP riêng để mọi ứng dụng cùng gọi. Mỗi backend giữ worker và phiên làm rõ riêng; không chia sẻ worker giữa bản gốc và bản chụp.

## Chuyển phiên bản kho BCTC đã kiểm thử

Trong WSL, từ thư mục gốc của repo, dùng đường dẫn `host_python` trong `local/machine.json` để chạy các lệnh sau. `release.json` là descriptor của kho đã qua kiểm thử web riêng.

```bash
R2_HOST_PYTHON=/path/to/host-venv/bin/python
"$R2_HOST_PYTHON" -B scripts/financial-r2/manage.py status --repo "$PWD"
"$R2_HOST_PYTHON" -B scripts/financial-r2/manage.py confirm --repo "$PWD" --smoke-case /path/to/current-smoke.json
"$R2_HOST_PYTHON" -B scripts/financial-r2/manage.py activate --repo "$PWD" --release /path/to/release.json --smoke-case /path/to/candidate-smoke.json
"$R2_HOST_PYTHON" -B scripts/financial-r2/manage.py rollback --repo "$PWD" --smoke-case /path/to/previous-smoke.json
```

`activate` kiểm manifest, chỉ mục và SHA-256 của các PDF trước khi khởi động lại API/worker đang do launcher quản lý. Catalog mới cần giữ đủ PDF đang phục vụ. Có thể có một khoảng gián đoạn ngắn trên API. Khi cùng instance API qua được hai ca smoke, launcher ghi cặp release và biên nhận serving trong một lần thay tệp `home/state/financial-releases.json`. Nếu smoke lỗi, launcher nạp lại bản đang chọn trên đĩa và giữ biên nhận cũ. Sau gián đoạn, lặp lại lệnh với cùng descriptor và hồ sơ smoke. Nếu API đã chạy đúng ứng viên, launcher xác minh tại chỗ trước khi ghi. Frontend và PostgreSQL dùng các tiến trình hiện có.

Hồ sơ smoke JSON có `schema_version: 1`, `trace_path` tuyệt đối dùng chung với `BCTC_R2_QDRANT_TRACE`, và hai mục `exact`, `narrative`. Mỗi mục khai báo `document_id`, `question`, `source_id`, `page`, `source_box` chuẩn hóa `{x,y,w,h}`, `answer_contains` và `source_contains`. Ca `exact` thêm `exact: {value, unit}`. Mặc định dùng Chat SSE. `financial_api` dùng khi staging có tuyến QA đặt được conversation scope. Release FAISS ghi trace với `requested_backend=faiss`. Release shadow yêu cầu lượt search Qdrant đã hoàn tất và FAISS cấp ứng viên cho RRF.

Khi Prefect gọi trình quản lý, khai báo `serving_state` bằng đường dẫn tuyệt đối tới `home/state/financial-releases.json`. `activate_command` cần truyền `--smoke-case` và kết thúc bằng `--release` để Prefect nối đường dẫn `last-verified.json`. Prefect chỉ cập nhật trạng thái served sau khi API và biên nhận mới khớp cùng instance.

`rollback` chuyển lại cả catalog và chỉ mục liền trước. Giữ các thư mục release cũ để người dùng còn mở được PDF từ lịch sử. Launcher lưu bằng chứng nguồn theo cuộc trò chuyện, lượt và revision trong `home/state/report-sources.sqlite3`. Các lượt tạo trước khi có nơi lưu này có thể mở lại nguồn trong catalog R2 gốc nếu lịch sử đã lưu trích dẫn của báo cáo đó.

## Tắt BCTC / quay lui vận hành

```powershell
& .\scripts\financial-r2\Rollback.ps1
```

Lệnh này dừng đúng bản đang quản lý rồi mở lại **cùng source, cùng branch** với BCTC tắt. Nếu dừng lỗi thì không tiếp tục khởi động. Nó không reset/switch Git hoặc xóa dữ liệu. Có thể chạy `Start.ps1 -DisableFinancialReports` sau khi dừng để đạt cùng kết quả. Muốn bật BCTC lại: Stop rồi Start bình thường.

Nếu frontend mới khởi động thất bại, Start dọn các process vừa tạo trong chính lượt đó. Backend/frontend đang được tái sử dụng từ lượt trước không bị dừng như một phần dọn lỗi này.

Tiến trình API quản lý collector Thị trường theo `MARKET_AUTO_ENABLED` và `MARKET_DATA_MODE`. Telegram, Cloudflare Tunnel và worker RSS hoặc ETL BCTC định kỳ có quy trình riêng. Phiên SSI Trading chỉ được mở khi người dùng thực hiện luồng kết nối tương ứng.

## Đối chiếu vector R2 bằng Qdrant

Worker giữ FAISS làm nguồn ứng viên cho RRF. Chế độ `shadow` gửi cùng
vector BGE-M3 đã mã hóa sang Qdrant, đối chiếu theo điểm và thứ tự chunk,
rồi ghi biên nhận JSONL nội bộ. `trace` đo FAISS riêng để làm mốc. Bỏ biến
chế độ để chạy theo cấu hình thông thường.

Chuẩn bị Qdrant riêng cho phép thử. Lệnh dưới đây đọc release đã ghim và
xác minh toàn bộ vector FP32 sau khi nạp. Chạy từ thư mục gốc bằng môi
trường R2 có NumPy và HTTPX, với dữ liệu QA đặt ở ổ C.

```bash
export PYTHONPATH="$PWD/backend"
python -m scripts.prepare_financial_dense_qdrant \
  --release /mnt/c/qa/base/release.json \
  --bundle-manifest-sha256 "$VERIFIED_BUNDLE_MANIFEST_SHA256" \
  --url http://127.0.0.1:19633 \
  --output /mnt/c/qa/qdrant-inventory.json
export BCTC_R2_QDRANT_MODE=shadow
export BCTC_R2_QDRANT_ENDPOINT=http://127.0.0.1:19633
export BCTC_R2_QDRANT_INVENTORY=/mnt/c/qa/qdrant-inventory.json
export BCTC_R2_QDRANT_INVENTORY_SHA256="$(sha256sum "$BCTC_R2_QDRANT_INVENTORY" | cut -d' ' -f1)"
export BCTC_R2_QDRANT_TRACE=/mnt/c/qa/qdrant-worker.jsonl
export BCTC_R2_QDRANT_EPSILON=0.000001
```

Đặt epsilon đã chốt trên tập phát triển trước khi chạy tập đo. Service Qdrant
có xác thực nhận khóa đọc qua `BCTC_R2_QDRANT_READ_API_KEY`. Trace cần đường
dẫn tuyệt đối bên ngoài bundle. Trace ghi backend yêu cầu, backend cấp ứng viên
cho RRF, trạng thái gọi Qdrant, lý do fallback, pin release và tài liệu. Tệp này
chứa ID nội bộ dùng trong nghiệm thu.

Chạy launcher R2 như thường để worker nhận biến môi trường. Khi cần kiểm riêng
giao thức worker bằng fixture offline, dùng entrypoint repo-owned với bản
revision đã ghim.

```bash
python -I -B backend/scripts/financial_qdrant_worker.py \
  --revision-worker /mnt/c/qa/revision/revision_worker.py \
  /mnt/c/qa/base/bundle/integration/worker.py \
  --bundle-root /mnt/c/qa/base/bundle --offline
```

So sánh trên cùng release, cùng vector truy vấn và cùng cấu hình CPU. Ghi riêng
thời gian embedding, FAISS, kiểm số point, Qdrant và rerank. Đọc kết quả
`rank_comparison_eligible`, `candidate_eligible` và `rrf_backend` trước khi
tính tỷ lệ đạt.

## Trước khi bàn giao

Kiểm một câu giá/tin đã lưu trên chat thường; hỏi BCTC rõ và mơ hồ; mở trích dẫn; tải lại lịch sử; thử sai quyền; tắt BCTC rồi xác nhận chat thị trường/tin vẫn chạy. Phân biệt lỗi có sẵn ở bản gốc với lỗi mới do tích hợp. Không dùng cache hoặc fixture để gọi một lượt chưa lấy được dữ liệu live là đã đạt.
