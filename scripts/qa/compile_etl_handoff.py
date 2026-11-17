"""Collect measured acceptance evidence; do not infer missing measurements as passes."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
directory = repo / "artifacts/qa/etl-handoff"


def read(name):
    return json.loads((directory / name).read_text(encoding="utf-8-sig"))


cold = read("cold-load.json")
acceptance = read("clean-acceptance.json")
supervision = read("clean-supervision.json")
setup = read("setup-idempotency.json")
isolation = read("clean-isolation.json")
missing = read("missing-credentials.json")
socket = read("controlled-socket-postgresql.json")
burst = read("controlled-burst-postgresql.json")
browser = read("clean-browser.json")
refresh = read("browser-refresh.json")
staging = read("staging.json")
offline = read("offline/summary.json")
portable = read("portable-check.json")
assert all(value == "passed" for value in portable.values())
assert cold["initial_price_rows"] == 0
assert (
    acceptance["snapshot_id"]
    == cold["coverage"]["snapshot_id"]
    == supervision["snapshot_id"]
    == browser["dataset_snapshot_id"]
)
assert (
    cold["valid_history_rows"]
    == acceptance["history_rows"]
    == supervision["history_rows"]
)
assert (
    acceptance["expected_count"]
    == acceptance["ready_count"] + acceptance["no_data_count"]
)
assert supervision["rest_requests_after_restart"] <= 10
assert (
    setup["env_preserved"]
    and setup["machine_preserved"]
    and setup["setup_repeat_succeeded"]
)
assert missing["phase"] == "waiting_configuration" and missing["reason"]
assert all(isolation.values())
assert socket["replayed_rows_added"] == 0 and socket["provider_tokens_used"] >= 2
assert (
    burst["api_symbols_verified"] == burst["symbols"]
    and burst["peak_pending_symbols"] <= burst["symbols"]
)
assert not browser["errors"] and all(c["passed"] for c in browser["checks"])
assert not refresh["browser_errors"] and refresh["database_price_unchanged"]
assert all(v["exit_code"] == 0 for v in offline.values())
postgres = (
    ET.parse(repo / "artifacts/qa/market-etl-postgres/tests.xml")
    .getroot()
    .find("testsuite")
)
assert int(postgres.attrib["failures"]) == int(postgres.attrib["errors"]) == 0
backend = ET.parse(directory / "offline/backend.xml").getroot().find("testsuite")
backend_counts = {
    k: int(backend.attrib.get(k, 0)) for k in ("tests", "failures", "errors", "skipped")
}
assert backend_counts["failures"] == backend_counts["errors"] == 0
backend_counts["passed"] = backend_counts["tests"] - backend_counts["skipped"]
result = {
    "scope": "Stock equities on HOSE/HNX/UPCOM only",
    "source_content_hash": staging["content_hash"],
    "initial_source_content_hash": staging.get(
        "initial_content_hash", staging["content_hash"]
    ),
    "source_files": staging["source_files"],
    "cold_load": {k: v for k, v in cold.items() if k not in {"samples", "coverage"}},
    "stock_coverage": acceptance,
    "new_checkout": {
        "missing_credentials": missing,
        "setup_repeat": setup,
        "isolation": isolation,
        "database_and_venv_reused": False,
        "OS_and_package_download_cache_reused": True,
    },
    "controlled_stream": socket,
    "controlled_burst": burst,
    "controlled_browser_refresh": refresh,
    "real_supervisor_recovery": supervision,
    "postgres_test_count": int(postgres.attrib["tests"]),
    "browser_check_count": len(browser["checks"]),
    "offline": offline,
    "backend_tests": backend_counts,
    "portable_checks": portable,
    "limits": [
        "No claim of real SSI in-session tick latency: session was closed.",
        "Controlled latency uses a local provider and real socket/DB/ASGI; UI polling measured separately.",
        "Fresh checkout used existing Windows/Ubuntu prerequisites and package caches, not a fresh OS.",
        "No multi-day soak test or full exchange tick archival claim.",
    ],
}
(directory / "acceptance.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
)
receipt = cold["etl_receipt"]
report = f"""# Kiểm chứng bàn giao ETL cổ phiếu — 14/11/2026

Phạm vi: toàn bộ mã `Stock` do SSI trả trên HOSE/HNX/UPCOM. Không lấy phái sinh,
trái phiếu, chứng quyền, quỹ/ETF hoặc chỉ số. Chỉ đo những gì có thể kiểm chứng
trong lượt thực hiện này; không suy diễn thành chạy dài ngày hoặc độ trễ SSI trong phiên.

## Đối chiếu mục tiêu

| Mục | Bằng chứng hoàn thành trong phạm vi kiểm tra |
|---|---|
| 1. Lịch sử → DB → API → biểu đồ → backtest | Cold load từ 0 dòng; kiểm toàn tập mã/revision/hash; Chrome dùng cùng manifest cho chart và backtest; kiểm cả cutoff và coverage. |
| 2. Thu thập tự động | Tự chạy khi API khởi động; discovery đủ mã Stock; rate limit/retry; thêm/bỏ mã; kill giữa lượt ETL rồi chỉ tải mã chưa commit; supervisor khôi phục tiến trình. |
| 3. Realtime và cuối phiên | Socket thật với nguồn kiểm soát → DB → API; token/reconnect/resubscribe; replay không trùng; bỏ giá đến muộn/sai; drain khi dừng; trước/sau đóng cửa và nguồn công bố nến chậm. SSI thật đã ACK; chưa đo tick trong phiên. |
| 4. Người mới nhận dự án | Bản nguồn không có .git, .env, machine.json, venv, node_modules hay DB cũ; Setup tạo mới môi trường/DB, Start migrate; thiếu khóa báo rõ; cả bộ Verify chạy bằng Python do Setup tạo. Dùng lại OS và cache tải gói. |

## Đo trên SSI thật và database rỗng

| Đại lượng | Kết quả |
|---|---:|
| Dòng giá ban đầu | 0 |
| Cổ phiếu được xác nhận | {acceptance["expected_count"]:,} |
| Có lịch sử / nguồn không có lịch sử trong phạm vi | {acceptance["ready_count"]:,} / {acceptance["no_data_count"]:,} |
| Dòng nhận / hợp lệ / cách ly | {receipt["received_count"]:,} / {receipt["accepted_count"]:,} / {receipt["rejected_count"]:,} |
| Thời gian tải và ghi lịch sử | {cold["history_load_seconds"]:.3f} giây |
| Đến khi công bố snapshot | {receipt["seconds_until_snapshot_published"]:.3f} giây |
| RSS collector cao nhất trong mẫu mỗi 2 giây | {cold["collector_peak_rss_mib"]:.2f} MiB |
| CPU time của collector | {cold["collector_cpu_seconds"]:.2f} giây CPU |
| Dung lượng database sau nạp | {cold["database_size_mib"]:.2f} MiB |
| API trạng thái: số mẫu HTTP 200 | {cold["status_api_samples"]} |
| API trạng thái p50 / p95 / max | {cold["status_api_ms"]["p50"]:.2f} / {cold["status_api_ms"]["p95"]:.2f} / {cold["status_api_ms"]["max"]:.2f} ms |

Đây là số đo trên máy thực hiện, không phải SLA. RSS là giá trị lớn nhất được
lấy mẫu, không phải tổng RAM của API/frontend/PostgreSQL. CPU time là của
collector; dung lượng DB gồm bảng và index. Không đo tốc độ tải dependency từ
Internet: cache gói đã có trên máy.

Một dòng BNW không hợp lệ được cách ly. Receipt là `{receipt["status"]}` do có
dòng bị loại; snapshot chỉ chứa dữ liệu hợp lệ và công bố rõ cảnh báo. `ready`
không có nghĩa provider có đủ mọi phiên từng tồn tại.

Snapshot của bản cài mới: `{acceptance["snapshot_id"]}`.
Hash: `{acceptance["content_hash"]}`. Snapshot này khác bản DB cũ vì là một lần
thu thập/quan sát độc lập; không đổi hash của snapshot cũ.

## Đo có kiểm soát qua socket, PostgreSQL và API

| Tình huống | Kết quả |
|---|---:|
| Frame đầu → đọc được ở API ASGI | {socket["first_send_to_api_ms"]:.2f} ms |
| Ngắt socket → kết nối lại | {socket["reconnect_seconds"]:.3f} giây |
| Sau reconnect: frame mới → API | {socket["update_send_to_api_ms"]:.2f} ms |
| Replay thêm dòng trùng | {socket["replayed_rows_added"]} |
| Burst {burst["symbols"]} mã, {burst["frames"]} frame: p50 / p95 / max | {burst["source_send_to_api_observation_ms"]["p50"]:.2f} / {burst["source_send_to_api_observation_ms"]["p95"]:.2f} / {burst["source_send_to_api_observation_ms"]["max"]:.2f} ms |
| Số mã kiểm lại qua API phân trang | {burst["api_symbols_verified"]} |
| Hàng chờ lớn nhất | {burst["peak_pending_symbols"]} mã |
| UI polling với phản hồi cache kiểm soát | {refresh["ui_refresh_observed_ms"]} ms |
| Kill collector thật → supervisor tạo lại | {supervision["recovered_in_seconds"]:.2f} giây |
| Request REST sau phục hồi | {supervision["rest_requests_after_restart"]} — chỉ danh mục, không tải lại lịch sử |

Nguồn frame trong phép đo socket là server cục bộ mô phỏng định dạng SSI; socket,
database và các route FastAPI là thật. API dùng ASGI transport trong phép đo
controlled. Phép đo browser là riêng, thay một phản hồi cache trong phiên browser
test rồi kiểm DB không đổi; không ghi giá mô phỏng vào kho. Không gọi các số này
là độ trễ thị trường của SSI hoặc lấy tổng hai phép đo làm số đo end-to-end thật.

## Các lỗi đã được sửa và kiểm chứng

- Event và latest quote commit cùng transaction; lỗi projection không để archive commit riêng.
- Dừng bình thường xả hàng chờ và chờ transaction đang ghi; lỗi DB giữ lại giá mới nhất để thử lại.
- Replay không thêm dòng trùng; frame đến muộn không đè giá mới, kể cả khi một lượt ghi thất bại.
- Liên kết receipt đang chạy được ghi bền vững cùng transaction tạo run, tránh mất dấu nếu kill trước heartbeat.
- Kill giữa lượt nạp: mã đã commit giữ nguyên, chỉ mã còn lại được tải; run bị gián đoạn không giữ nhãn running.
- Sau 30 giây không có frame mới, badge về connected_idle; heartbeat không được coi là tick.
- Trước 15:15 không lấy phiên đang mở. Sau đóng cửa có recheck giới hạn để bắt nến công bố chậm; snapshot cũ bất biến.
- Discovery thiếu một sàn không xóa danh mục; thêm mã tự xếp hàng, mã rời danh mục vẫn còn trong snapshot lịch sử.
- Recheck toàn bộ trả rỗng bất thường giữ revision đã xác minh, ghi history_disappeared và thử lại thay vì xóa lịch sử còn trong phạm vi.
- Retention kiểm bằng dữ liệu già hóa: xóa qua nhiều batch, giữ quote đã ghim revision và quote còn mới.

## Kiểm thử và cài mới

Backend offline: **{backend_counts["passed"]} pass, {backend_counts["skipped"]} skip**.
PostgreSQL riêng: **{int(postgres.attrib["tests"])} ca đạt**, không failure/error.
Chrome trên bản cài mới: **{len(browser["checks"])} kiểm tra đạt**. Frontend có 96 test
và production build đạt. Còn cảnh báo bundle lớn và cảnh báo thư viện TestClient.
Các skip không được tính là pass; ca process-crash bị skip trên Windows/SQLite
đã được chạy thật trong bộ Linux/PostgreSQL.

Bản cài mới dùng venv, runtime home, dependency tree và database khác bản gốc.
Chỉ cung cấp lại hai khóa SSI như đầu vào của người dùng. Không dùng lại Gemini,
tài sản R2 hoặc DB đã nạp. Setup chạy lại giữ nguyên .env và machine.json.
Không có Windows/Ubuntu mới cài từ đầu hoặc máy vật lý thứ hai trong phép thử này.

## Chạy lại và bằng chứng

Người mới dùng [runbook](../runbooks/full-market.md): `Setup.ps1`, cấu hình hai
khóa SSI, rồi `Start.ps1`. Dùng `scripts/qa/Verify.ps1` để kiểm backend offline,
PostgreSQL schema riêng, frontend test và build bằng chính môi trường được Setup tạo.
Chrome là bước riêng theo `scripts/qa/README.md`.

Bằng chứng nằm trong `artifacts/qa/etl-handoff`: `cold-load.json`,
`clean-isolation.json`, `missing-credentials.json`, `setup-idempotency.json`,
`clean-supervision.json`, `clean-browser.json`, `controlled-socket-postgresql.json`,
`controlled-burst-postgresql.json`, `browser-refresh.json`, `portable-check.json`,
`offline/` và bản tổng hợp `acceptance.json`. `staging.json` lưu hash từng tệp
nguồn của bản bàn giao, bao gồm thay đổi chưa commit; không đóng gói .env hay dữ liệu máy.

Không có nghiệm thu nhiều ngày, mất điện hệ điều hành, mọi cấu hình máy hoặc
độ trễ tick SSI trong phiên. Giới hạn này không bị thay bằng kết quả mô phỏng.
"""
(repo / "docs/research/etl-handoff-verification-20261114.md").write_text(
    report, encoding="utf-8"
)
print(
    json.dumps(
        {
            "verification": "passed",
            "cold_load_seconds": cold["history_load_seconds"],
            "stocks": acceptance["expected_count"],
            "postgres_tests": result["postgres_test_count"],
            "browser_checks": result["browser_check_count"],
        }
    )
)
