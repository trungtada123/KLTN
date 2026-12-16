"""Readable three-way view of locked live outputs and deterministic intervention."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / 'runs/source_catalog_v5_20261104_a'
DERIVED = ROOT / 'runs/source_scope_postprocess_20261104_b'
OUT = ROOT / 'runs/source_scope_handoff_20261104_a'


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def lines(path):
    return [json.loads(s) for s in path.read_text(encoding='utf8').splitlines()]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def esc(value):
    return html.escape(str(value or ''), quote=True)


def new(path, text):
    with path.open('x', encoding='utf8') as stream:
        stream.write(text)


def relative(path):
    import os
    return os.path.relpath(path, OUT).replace('\\', '/')


def check_gate(run):
    gate = read(run / 'gate_review.json')
    lock = read(run / 'live_attempt_001/predictions_lock.json')
    assert digest(run / 'live_attempt_001/paired_outcomes.jsonl') == gate['outcomes_sha256'] == lock['outcomes_sha256']
    assert digest(run / 'preregistration.json') == gate['preregistration_sha256'] == lock['preregistration_sha256']
    for name, expected in gate['review_pins'].items():
        assert digest(run / name) == expected
    assert digest(run / 'source_geometry_verification.json') == gate['source_geometry_verification_sha256']
    return gate, lock


def main():
    live_gate, live_lock = check_gate(LIVE)
    derived_gate, derived_lock = check_gate(DERIVED)
    assert derived_lock['new_generation_accuracy_claim'] is False
    assert derived_lock['C5_lock_sha256'] == digest(LIVE / 'live_attempt_001/predictions_lock.json')
    live = lines(LIVE / 'live_attempt_001/paired_outcomes.jsonl')
    derived = {r['case_id']: r for r in lines(DERIVED / 'live_attempt_001/paired_outcomes.jsonl')}
    reviews = [{r['case_id']: r for r in gate['records']} for gate in (live_gate, derived_gate)]
    assert len(live) == len(derived) == 34
    for row in live:
        assert row['arms']['v10_control'] == derived[row['case_id']]['arms']['v10_control']
        assert reviews[0][row['case_id']]['arms']['v10_control'] == reviews[1][row['case_id']]['arms']['v10_control']
    service = read(LIVE / 'service_receipt_final.json')
    assert service['version'] == 'pilot-a-v10-dialogue' and service['model_state'] == 'READY'
    OUT.mkdir(exist_ok=False)
    responses = [read(path).get('http_status') for path in
        (LIVE / 'live_attempt_001/provider/records').glob('*/attempt_*_response.json')]
    assert len(responses) == live_lock['provider_state']['calls_total']
    cohorts = list(live_gate['counts'])
    counts = {}
    summary = []
    for cohort in cohorts:
        ids = [row['case_id'] for row in live if row['cohort'] == cohort]
        values = [Counter(reviews[0][i]['arms']['v10_control']['answer_verdict'] for i in ids),
                  Counter(reviews[0][i]['arms']['statement_candidate']['answer_verdict'] for i in ids),
                  Counter(reviews[1][i]['arms']['statement_candidate']['answer_verdict'] for i in ids)]
        counts[cohort] = {'cases': len(ids), **{name: dict(value) for name, value in
            zip(('v10', 'c5_live', 'same_proposal_scope_v2'), values)}}
        summary.append('<tr><td>' + esc(cohort) + '</td><td>' + str(len(ids)) + '</td>'
                       + ''.join('<td>' + str(value['CORRECT_SUPPORTED']) + '</td>' for value in values) + '</tr>')
    cards = []
    for row in live:
        identity = row['case_id']
        entries = [(LIVE, row['arms']['v10_control'], reviews[0][identity]['arms']['v10_control'], 'V10 live', 'v10_control'),
                   (LIVE, row['arms']['statement_candidate'], reviews[0][identity]['arms']['statement_candidate'], 'C5 live', 'statement_candidate'),
                   (DERIVED, derived[identity]['arms']['statement_candidate'], reviews[1][identity]['arms']['statement_candidate'],
                    'Cùng proposal C5 + sửa selector', 'statement_candidate')]
        sections = []
        question = next(entry.get('question') for _, entry, _, _, _ in entries if entry.get('question'))
        for run, entry, review, label, arm in entries:
            result = (((entry.get('answer') or {}).get('payload') or {}).get('result') or {})
            interpret = (entry.get('resolve') or entry.get('interpret') or {}).get('payload') or {}
            image_links = []
            for page in entry.get('source_pages') or []:
                if page.get('png_valid'):
                    path = run / f'live_attempt_001/source_pages/{arm}_{identity}_{page["page"]}.png'
                    assert digest(path) == page['sha256']
                    image_links.append('<a target="_blank" rel="noopener" href="' + esc(relative(path))
                                       + '">PDF trang ' + str(page['page']) + '</a>')
            citations = ''.join('<details><summary>' + esc(cite.get('source_id')) + '</summary><pre>'
                                + esc(cite.get('quote')) + '</pre></details>' for cite in result.get('citations') or [])
            if result.get('answer_text'):
                answer = result['answer_text']
            elif entry.get('action') == 'CLARIFY':
                answer = json.dumps(interpret, ensure_ascii=False, indent=2)
            else:
                answer = '[Không phát đáp án]'
            sections.append('<section><h3>' + esc(label) + '</h3><p><b>' + esc(review['answer_verdict'])
                + '</b></p><p>' + esc(review['reason']) + '</p><p>Route: ' + esc(entry['status']) + ' / '
                + esc(result.get('status')) + '</p><pre class="answer">' + esc(answer) + '</pre><p>'
                + ' · '.join(image_links) + '</p><details><summary>Query và lựa chọn nguồn</summary><pre>'
                + esc(json.dumps({'resolved_question': interpret.get('resolved_question'),
                                 'statement_answer_selection': result.get('statement_answer_selection')}, ensure_ascii=False, indent=2))
                + '</pre></details>' + citations + '</section>')
        cards.append('<article id="' + esc(identity) + '"><h2>' + esc(identity) + ' · ' + esc(row['cohort'])
                     + '</h2><p><strong>' + esc(question) + '</strong></p><div class="triple">'
                     + ''.join(sections) + '</div></article>')
    content = ('<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>Kết quả sửa phạm vi bảng và citation</title><style>body{font:16px/1.6 system-ui;margin:auto;max-width:1700px;'
        'padding:24px;background:#eef4fa;color:#163751}header,article{padding:24px;background:white;border:1px solid #b9cfdf;'
        'border-radius:12px;margin:20px 0}.triple{display:grid;grid-template-columns:repeat(3,1fr);gap:24px}section{min-width:0}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}.answer{background:#eef6ff;padding:14px}a{color:#135f9e}'
        'th,td{padding:10px;border:1px solid #b9cfdf;text-align:left}table{border-collapse:collapse;width:100%}'
        '@media(max-width:1100px){.triple{grid-template-columns:1fr}}</style><header>'
        '<h1>Sửa phạm vi bảng và citation: kết quả đầy đủ</h1><p>34 câu gồm 9 câu mới DEV và 25 hồi quy. '
        'Review AI hỗ trợ, chưa được human nghiệm thu. Câu mới trên ba báo cáo đã nghiên cứu không chứng minh báo cáo unseen.</p>'
        '<p><b>C5 live: ' + esc(live_gate['decision']) + ' (' + esc(live_gate['gate']) + '). '
        'Sửa selector trên cùng proposals: ' + esc(derived_gate['decision']) + ' (' + esc(derived_gate['gate']) + ').</b></p>'
        '<p>Cột thứ ba không gọi LLM mới: giữ nguyên toàn bộ query, Top5, input, prompt, schema và raw provider proposals C5. '
        'Chỉ thay bước chọn nguồn sau parse; đây là đối chứng deterministic, không phải accuracy của một lần sinh mới. '
        'Nguồn được mở lại từ catalog input bất biến của C5. Không gộp điểm tốt theo từng câu.</p>'
        '<p>Provider live: ' + esc(dict(Counter(responses))) + '; không retry ngữ nghĩa. '
        'V10 đã READY lại, candidate chưa bật. FPT chưa mở; không phê duyệt production.</p>'
        '<table><tr><th>Nhóm</th><th>Số câu</th><th>V10 đúng có nguồn</th><th>C5 live</th><th>Cùng proposal + selector</th></tr>'
        + ''.join(summary) + '</table><p>Phép chiếu retrieval 150 câu riêng: 134→135, bằng bản C4; không chứng minh tăng thêm retrieval.</p>'
        '<p><a href="' + esc(relative(LIVE / 'gate_review.json')) + '">Gate C5</a> · <a href="'
        + esc(relative(DERIVED / 'gate_review.json')) + '">Gate deterministic</a> · <a href="'
        + esc(relative(DERIVED / 'live_attempt_001/field_change_ledger.jsonl')) + '">Ledger thay đổi</a> · <a href="'
        + esc(relative(LIVE / 'service_receipt_final.json')) + '">Trạng thái V10</a></p></header>'
        + ''.join(cards) + '</html>')
    new(OUT / 'index.html', content)
    receipt = {'status': 'LOCKED_LIVE_AND_SAME_PROPOSAL_HANDOFF', 'created_at': datetime.now(timezone.utc).isoformat(),
        'pairs': 34, 'counts': counts, 'C5_live_gate_sha256': digest(LIVE / 'gate_review.json'),
        'deterministic_gate_sha256': digest(DERIVED / 'gate_review.json'),
        'C5_outcomes_sha256': live_lock['outcomes_sha256'], 'derived_outcomes_sha256': derived_lock['outcomes_sha256'],
        'dashboard_sha256': digest(OUT / 'index.html'), 'script_sha256': digest(Path(__file__)),
        'provider_http_counts': dict(Counter(responses)), 'new_provider_generations': 0,
        'production_approved': False, 'human_financial_acceptance_performed': False}
    new(OUT / 'handoff_receipt.json', json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: v for k, v in receipt.items() if k != 'counts'}))


if __name__ == '__main__':
    main()
