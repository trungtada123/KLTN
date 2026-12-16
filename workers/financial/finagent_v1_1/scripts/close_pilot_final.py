"""Publish the fixed nine-case pilot decision without generation or rescoring."""
from collections import Counter
import html
import json
from pathlib import Path
from run_pilot_final import ROOT, RUN, read, sha, write, require


def main():
    attempt = RUN / 'live_attempt_001'
    lock = read(attempt / 'predictions_lock.json')
    review = read(RUN / 'independent_semantic_review.json')
    rows = [json.loads(line) for line in (attempt / 'outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    require(sha(attempt / 'outcomes.jsonl') == lock['outcomes_sha256'] == review['outcomes_sha256'], 'CLOSEOUT_HASH')
    verdicts = {row['case_id']: row for row in review['records']}
    require(len(rows) == len(verdicts) == 9, 'CLOSEOUT_COUNT')
    labels = {'CORRECT_SUPPORTED': 'Đúng số và có nguồn',
        'LIMITATION_SUPPORTED': 'Đúng: báo cáo không công bố số',
        'ANSWERABLE_BUT_UNANSWERED': 'Chưa trả được câu có đáp án',
        'OPERATIONAL_ERROR_UNMEASURED': 'Chưa đo được: lỗi API 503'}
    transport = []
    for path in (RUN / 'provider/records').glob('*/attempt_*_response.json'):
        response = read(path)
        transport.append(response.get('http_status'))
    cards = []
    esc = lambda text: html.escape(str(text or ''))
    for row in rows:
        verdict = verdicts[row['case_id']]
        result = (((row.get('answer') or {}).get('payload') or {}).get('result') or {})
        links = ''.join(f'<a href="live_attempt_001/source_pages/pilot_final_{esc(row["case_id"])}_{page["page"]}.png">Trang {page["page"]}</a> '
            for page in row.get('source_pages') or [] if page.get('png_valid'))
        cites = ''.join(f'<li><strong>{esc(cite["source_id"])}</strong>: {esc(cite["quote"])}</li>'
            for cite in result.get('citations') or [])
        cards.append(f'<article><h2>{esc(row["case_id"])} — {esc(labels[verdict["verdict"]])}</h2>'
            f'<p class="query">{esc(row["question"])}</p><p>{esc(result.get("answer_text") or "Không có đáp án số được phát hành.")}</p>'
            f'<p class="reason">{esc(verdict["reason"])}</p><p>{links}</p>'
            f'<details><summary>Citation nguyên văn</summary><ul>{cites or "Không có citation."}</ul></details></article>')
    page = '<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
    page += '<title>Chốt kiểm pilot — 9 ca</title><style>body{font:16px/1.55 system-ui;margin:auto;padding:24px;max-width:1100px;background:#f1f5f9;color:#102b43}h1{font-size:28px}h2{font-size:19px}article{background:white;padding:20px;margin:18px 0;border-radius:12px;border-left:5px solid #2563a5}a{color:#1655a1}.query{font-weight:600}.reason{color:#475569}li{overflow-wrap:anywhere;white-space:pre-wrap}p{white-space:pre-wrap}</style>'
    page += '<h1>Đã chốt vòng kiểm 9 ca: giữ V10</h1><p>5 đáp án số đúng có nguồn; 1 xác nhận có nguồn rằng số không được công bố; 2 câu chưa trả được; 1 lỗi API 503. Không phải phép đo accuracy tổng quát. Review do AI hỗ trợ, chưa có nghiệm thu tài chính của con người.</p>'
    page += '<p>Ba câu rõ đều đi thẳng tới tìm kiếm. Câu cần làm rõ giữ đúng lựa chọn quý III. Phép trừ ACB đã được hoàn thành bằng Decimal từ hai ô có nguồn. Không chạy bù chọn lọc hoặc sửa tiếp theo kết quả này.</p>'
    page += '<p>Hai giới hạn đầu vào còn lại: bảng dòng tiền SAWACO trong Top5 chỉ còn cột tên/mã, thiếu hai cột số; câu ACB viết lại làm mất tên bảng rủi ro tiền tệ. Citation đúng cấu trúc không bù được phần bằng chứng thiếu.</p>'
    page += ''.join(cards) + '</html>'
    target = RUN / 'review_dashboard.html'
    with target.open('x', encoding='utf8') as stream:
        stream.write(page)
    receipt = {'decision': 'KEEP_V10', 'case_count': 9, 'verdict_counts': review['verdict_counts'],
        'provider_attempts': len(transport), 'http_status_counts': dict(Counter(map(str, transport))),
        'prediction_lock_sha256': sha(attempt / 'predictions_lock.json'),
        'outcomes_sha256': lock['outcomes_sha256'], 'review_sha256': sha(RUN / 'independent_semantic_review.json'),
        'source_verification_sha256': sha(RUN / 'source_geometry_verification.json'),
        'activation_gate_sha256': sha(RUN / 'activation_gate.json'), 'dashboard_sha256': sha(target),
        'FPT_opened': False, 'production_approved': False, 'human_financial_acceptance': False,
        'semantic_retries': 0, 'selected_reruns': 0}
    write(RUN / 'closeout.json', receipt)
    report = f'''# Chốt vòng pilot có giới hạn — 04/11/2026

Quyết định: **giữ V10; chưa bật bản thử mới**. Vòng này kết thúc sau đúng chín ca,
không mở thêm thí nghiệm ranking, không sửa theo outputs rồi chạy bù chọn lọc.

## Đã thực hiện

- Giữ retrieval/C5, BGE-M3/BM25/RRF, model và Top5; không lấy đáp án lưu làm generation mới.
- Sửa ba nguyên nhân hỏi lại thừa bằng cách phân biệt kỳ lũy kế, chỉ tiêu cha/con,
  và phần câu bị phủ định. Cả ba câu rõ đi thẳng SEARCH trong lần chạy thật.
- Thêm phép trừ Decimal chỉ khi hai ô, chỉ tiêu, ngày, đơn vị và phạm vi được nguồn chứng minh.
  Câu ACB thực tế trả đủ 8.521.343 − 6.931.761 = **1.589.582 Triệu VND**, có citation hai ô.
- Câu mơ hồ thực sự hỏi lại rồi giữ đúng lựa chọn quý III, không hỏi vòng lặp.

## Kết quả chín ca đã khóa

| Loại kết quả | Số ca |
|---|---:|
| Đáp án số đúng có nguồn | 5 |
| Có nguồn xác nhận báo cáo không công bố số | 1 |
| Câu có đáp án nhưng chưa trả được | 2 |
| Chưa đo được vì API 503 | 1 |

Đây là kiểm chẩn đoán/hồi quy, có AI hỗ trợ review. Không đại diện accuracy câu mới
hay báo cáo mới; không cộng câu từ chối hợp lý thành đáp án số đúng.

## Vì sao chưa bật

1. SAWACO dòng tiền mã50: `c1_table-8` thực tế có trong Top5 nhưng HTML chỉ giữ tên dòng
   và mã, không có 40.099.767.635 và (27.097.973.854). Cả prompt/model input thực tế đều thiếu
   hai số. Trúng tên bảng chưa chứng minh đủ dữ liệu. Model ABSTAIN trên đầu vào này;
   không đổ lỗi cho Decimal hoặc coi số ở registry ngoài input là số model đã được thấy.
2. ACB subtotal ngoại tệ: query viết lại mất cụm bảng phân tích rủi ro tiền tệ.
   Top5 thực tế là các bảng96/29/83/34/46; thiếu bảng99 và số1.190.986. Selector báo
   REQUIRED_TABLE_NOT_PROVEN. Ghi nhận việc mất ràng buộc và thiếu nguồn; chưa tuyên bố
   quan hệ nhân quả độc lập vì không chạy đối chứng mới.
3. HPG tài sản cố định: interpretation SEARCH nhưng answer API503 sau hai lần gọi vận hành.
   Câu này chưa được đo tài chính, không tính thành model trả sai.

## Kiểm kỹ thuật và vận hành

- 150 kiểm thử mới/liên quan PASS:95 query,51 completion,4 API/engine.
- 12 lượt đúng lịch sử phát lại trên hai bản lưu:24/24 không đổi;24 ID sai vẫn bị chặn.
  Các input cũ chưa có server-bound task; giới hạn này được lưu trong receipt.
- 8 bản nháp lưu được nhận xét kỹ thuật và vẫn PENDING_HUMAN_REVIEW; không ký nghiệm thu thay người.
- 25 tham chiếu citation,20 nguồn khác nhau và11 trang ảnh mở được kiểm theo registry,
  tọa độ và hash. UI/assets200; truy cập tài liệu không có quyền401.
- {len(transport)} lần gọi provider: {json.dumps(dict(Counter(map(str, transport))), ensure_ascii=False)}.
  Không có lỗi429/quota được ghi nhận;503 là lỗi dịch vụ trong lần chạy này.
- Không gọi lại chọn lọc; không đổi key để cứu điểm; V1/Gold/run cũ giữ nguyên; FPT không mở.

## Bàn giao

- Bảng chín câu/đáp án/nguồn: `runs/pilot_final_20261104_a/review_dashboard.html`.
- Outputs/locks và quyết định: cùng thư mục, `live_attempt_001/`, `activation_gate.json`, `closeout.json`.
- Bản sửa được giữ riêng trong ba package `finagent_query_pilot_final`,
  `finagent_pilot_task_completion`, `finagent_pilot_final`; chưa thay mặc định.
- Ứng dụng V10 dùng mã truy cập cũ ở http://127.0.0.1:8788/ . Trạng thái khôi phục
  thực tế được ghi riêng trong `service_restoration_verification.json`; READY chỉ xác nhận model,
  không cam kết quota hoặc độ đúng tài chính. Phạm vi vẫn là copilot nội bộ có review.
'''
    doc = ROOT / 'docs/pilot_final_bounded_results_20261104.md'
    with doc.open('x', encoding='utf8') as stream:
        stream.write(report)
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()
