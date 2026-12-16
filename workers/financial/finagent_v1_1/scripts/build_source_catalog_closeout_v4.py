"""Render the closed C4 decision without rerunning inference or changing scores."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/source_catalog_v4_20261103_d'
ARMS = ('v10_control', 'statement_candidate')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def escape(value):
    return html.escape(str(value or ''), quote=True)


def write_new(path, text):
    with path.open('x', encoding='utf-8') as stream:
        stream.write(text)


def main():
    gate_path = RUN / 'gate_review.json'
    gate = read(gate_path)
    lock = read(RUN / 'live_attempt_001/predictions_lock.json')
    outcome_path = RUN / 'live_attempt_001/paired_outcomes.jsonl'
    assert digest(outcome_path) == gate['outcomes_sha256'] == lock['outcomes_sha256']
    assert digest(RUN / 'preregistration.json') == gate['preregistration_sha256']
    assert all(digest(RUN / name) == expected for name, expected in gate['review_pins'].items())
    pairs = [json.loads(line) for line in outcome_path.read_text(encoding='utf-8').splitlines()]
    verdicts = {row['case_id']: row for row in gate['records']}
    inputs = {}
    for doc in ('acb_dev2', 'hpg_dev3', 'sawaco_dev'):
        pack = read(RUN / f'review_input_{doc}.json')
        assert pack['outcomes_sha256'] == lock['outcomes_sha256']
        inputs.update({row['case_id']: row for row in pack['records']})
    responses = [read(path) for path in (RUN / 'live_attempt_001/provider/records').glob('*/attempt_*_response.json')]
    provider_counts = Counter(str(row.get('http_status')) for row in responses)
    assert len(responses) == lock['provider_state']['calls_total']
    tables, cards = [], []
    for cohort, counts in gate['counts'].items():
        tables.append('<tr><td>' + escape(cohort) + '</td>' + ''.join(
            '<td>' + escape(json.dumps(counts[arm], ensure_ascii=False)) + '</td>' for arm in ARMS) + '</tr>')
    for pair in pairs:
        case_id = pair['case_id']
        item = inputs[case_id]
        sections = []
        for arm in ARMS:
            entry = item['arms'][arm]
            review = verdicts[case_id]['arms'][arm]
            pictures = []
            for page in entry.get('source_pages') or []:
                if page.get('png_valid'):
                    name = f'live_attempt_001/source_pages/{arm}_{case_id}_{page["page"]}.png'
                    assert (RUN / name).is_file()
                    pictures.append(f'<a href="{escape(name)}" target="_blank" rel="noopener">PDF trang {page["page"]}</a>')
            citations = []
            for cite in entry.get('citations') or []:
                citations.append('<details><summary>' + escape(cite.get('source_id')) + '</summary><pre>'
                                 + escape(cite.get('quote')) + '</pre></details>')
            sections.append('<section><h3>' + escape(arm) + '</h3><p class="verdict">'
                            + escape(review['answer_verdict']) + '</p><p>' + escape(review['reason'])
                            + '</p><p>Route: ' + escape(entry['route_status']) + ' · Answer: '
                            + escape(entry.get('answer_status')) + '</p><p>Query tìm kiếm: '
                            + escape(entry.get('resolved_question')) + '</p><pre class="answer">'
                            + escape(entry.get('answer_text') or '[Không phát đáp án]')
                            + '</pre><p>' + ' · '.join(pictures) + '</p>' + ''.join(citations) + '</section>')
        expectation = item.get('source_expectation') or {}
        proof = '<details><summary>Tiêu chí nguồn khóa trước chạy</summary><pre>' + escape(
            json.dumps(expectation, ensure_ascii=False, indent=2)) + '</pre></details>'
        cards.append('<article id="' + escape(case_id) + '"><h2>' + escape(case_id) + ' · '
                     + escape(pair['cohort']) + '</h2><p><strong>' + escape(item['question'])
                     + '</strong></p>' + proof + '<div class="pair">' + ''.join(sections) + '</div></article>')
    geometry = read(RUN / 'source_geometry_verification.json')
    receipt_path = RUN / 'service_receipt_final.json'
    service = read(receipt_path)
    assert service['version'] == 'pilot-a-v10-dialogue' and service['model_state'] == 'READY'
    page = ('<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Kết quả tích hợp C4 và quyết định pilot</title><style>'
            'body{font:16px/1.6 system-ui;max-width:1400px;margin:auto;padding:24px;background:#eef3f8;color:#173751}'
            'article,header{background:#fff;padding:24px;margin:20px 0;border:1px solid #bdd1e4;border-radius:12px}'
            '.pair{display:grid;grid-template-columns:1fr 1fr;gap:28px}section{min-width:0}'
            'pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}.answer{background:#eff6ff;padding:16px}'
            '.verdict{font-weight:bold}table{width:100%;border-collapse:collapse}td,th{border:1px solid #b7cbdc;padding:10px;text-align:left}'
            'a{color:#125ca2}summary{cursor:pointer}h1,h2,h3{line-height:1.3}@media(max-width:850px){.pair{grid-template-columns:1fr}}</style>'
            '<header><h1>Chốt phép thử tích hợp C4</h1><p><strong>Quyết định: ' + escape(gate['decision'])
            + ' · Gate ' + escape(gate['gate']) + '</strong></p><p>25 cặp gồm 6 câu mới DEV và 19 ca hồi quy; '
            'đã khóa toàn bộ ô kết quả, gồm cả lỗi vận hành và lượt chưa chạy. Review do AI hỗ trợ, chưa nghiệm thu tài chính bởi người dùng. '
            'Câu mới trên tài liệu DEV không phải kiểm báo cáo chưa từng xem.</p><p>V10 đã được kiểm READY lại; ứng viên C4 chưa bật. '
            'Không có phê duyệt production.</p><p>HTTP provider: ' + escape(json.dumps(provider_counts))
            + '. 100 là ngân sách cục bộ của phép thử; không phải bằng chứng quota key đã hết. '
            'Không chạy bù chọn lọc. ID citation không hợp lệ vẫn giữ lỗi kể cả số đúng.</p>'
            '<p><a href="gate_review.json">Quyết định và verdict</a> · <a href="live_attempt_001/predictions_lock.json">Khóa outputs</a> · '
            '<a href="source_geometry_verification.json">Kiểm vị trí nguồn</a> · <a href="service_receipt_final.json">Trạng thái pilot</a> · '
            '<a href="offline_catalog_150_projection/README.md">Đối chứng retrieval 150 câu riêng</a></p>'
            '<p>Đối chứng retrieval lưu sẵn: 134 → 135/150 đủ evidence canonical, chỉ một Top5 thay đổi. '
            'Đây là coverage, không phải accuracy đáp án; chỉ chấm Gold sau khóa projection. FPT không được mở.</p>'
            '<table><thead><tr><th>Nhóm</th><th>V10</th><th>C4</th></tr></thead><tbody>' + ''.join(tables)
            + '</tbody></table></header>' + ''.join(cards) + '</html>')
    target = RUN / 'review_dashboard.html'
    write_new(target, page)
    receipt = {'status': 'LOCKED_C4_CLOSEOUT_DASHBOARD_CREATED',
               'created_at': datetime.now(timezone.utc).isoformat(),
               'gate': gate['gate'], 'decision': gate['decision'], 'pairs': len(pairs),
               'gate_sha256': digest(gate_path), 'outcomes_sha256': lock['outcomes_sha256'],
               'dashboard_sha256': digest(target), 'script_sha256': digest(Path(__file__)),
               'provider_attempts': len(responses), 'provider_http_counts': dict(provider_counts),
               'geometry_counts': geometry['counts'], 'service_receipt_sha256': digest(receipt_path),
               'new_provider_calls': 0, 'production_approved': False}
    write_new(RUN / 'closeout_dashboard_receipt.json', json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == '__main__':
    main()
