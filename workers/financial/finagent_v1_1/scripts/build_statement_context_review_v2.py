"""Build post-lock review packs from the paired app run, with source evidence."""
from collections import defaultdict
import html
import json

from run_statement_context_eval_v2 import (
    CASES, EXPECTATIONS, PREVIOUS, PREREG, ROOT, RUN_ROOT, check, exclusive, file_hash, lines, read,
)


def esc(value):
    return html.escape(str(value or ''), quote=True)


def main():
    attempt = RUN_ROOT / 'live_attempt_001'
    lock_path = attempt / 'predictions_lock.json'
    lock = read(lock_path)
    reg = read(PREREG)
    outcome_path = attempt / 'paired_outcomes.jsonl'
    check(lock['status'] == 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES'
          and file_hash(outcome_path) == lock['outcomes_sha256']
          and file_hash(PREREG) == lock['preregistration_sha256']
          and file_hash(CASES) == reg['cases_sha256'] and file_hash(EXPECTATIONS) == reg['expectations_sha256'],
          'paired predictions are not locked against the sealed source expectations')
    expectations = {r['case_id']: r for r in lines(EXPECTATIONS)}
    for record in lines(PREVIOUS / 'source_expectations.jsonl'):
        expectations.setdefault(record['case_id'], record)
    packs = defaultdict(list)
    cards = []
    for row in lines(outcome_path):
        views = {}
        document = None
        question = None
        for arm, entry in row['arms'].items():
            document = document or entry.get('document_id')
            question = question or entry.get('question')
            answer = (entry.get('answer') or {}).get('payload') or {}
            result = answer.get('result') or {}
            trace = result.get('retrieval_trace') or {}
            interpret = (entry.get('resolve') or entry.get('interpret') or {}).get('payload') or {}
            views[arm] = {
                'route_status': entry['status'], 'interpret': entry.get('interpret'), 'resolve': entry.get('resolve'),
                'resolved_question': interpret.get('resolved_question'), 'action': interpret.get('action'),
                'answer_http_status': (entry.get('answer') or {}).get('http_status'),
                'answer_status': result.get('status'), 'answer_text': result.get('answer_text'),
                'claims': result.get('claims'), 'citations': result.get('citations'),
                'citation_validation': result.get('citation_validation'),
                'top5': result.get('top5'), 'context': result.get('context'),
                'source_catalog': result.get('source_catalog'), 'source_context_states': result.get('source_context_states'),
                'statement_selection': result.get('statement_answer_selection'),
                'lane': trace.get('statement_catalog_lane'),
                'baseline_top5_ids': trace.get('baseline_top5_ids'), 'top5_ids': trace.get('top5_ids'),
                'source_open': entry.get('source_open'), 'source_pages': entry.get('source_pages'),
                'request_artifact': result.get('request_artifact'),
            }
        if document is None:
            document = expectations.get(row['case_id'], {}).get('document_id')
        item = {**{k: row[k] for k in ('case_id', 'cohort')}, 'document_id': document, 'question': question,
                'source_expectation': expectations.get(row['case_id']), 'arms': views}
        packs[document].append(item)
        parts = []
        for arm, entry in views.items():
            pics = ''.join(f'<a href="live_attempt_001/source_pages/{esc(arm)}_{esc(row["case_id"])}_{pic["page"]}.png">PDF {pic["page"]}</a> '
                           for pic in entry.get('source_pages') or [] if pic.get('png_valid'))
            parts.append(f'<section><h3>{esc(arm)}</h3><p>{esc(entry["route_status"])} / {esc(entry["answer_status"])}</p>'
                         f'<p>Query: {esc(entry["resolved_question"])}</p><pre>{esc(entry["answer_text"])}</pre><p>{pics}</p>'
                         '<details><summary>Citation và ô nguồn</summary><pre>'+esc(json.dumps(entry['citations'], ensure_ascii=False, indent=2))+'</pre></details></section>')
        cards.append(f'<article><h2>{esc(row["case_id"])} · {esc(row["cohort"])}</h2><p><b>{esc(question)}</b></p>'
                     '<div class="pair">'+''.join(parts)+'</div></article>')
    for doc, items in packs.items():
        exclusive(RUN_ROOT / f'review_input_{doc}.json', {
            'outcomes_sha256': lock['outcomes_sha256'], 'expectations_sha256': reg['expectations_sha256'],
            'records': items})
    target = RUN_ROOT / 'review_workbench.html'
    with target.open('x', encoding='utf8') as stream:
        stream.write('<!doctype html><html lang="vi"><meta charset="utf-8"><title>V10 và ứng viên tìm bảng</title>'
          '<style>body{font:16px/1.6 system-ui;max-width:1400px;margin:auto;padding:24px;background:#eef3f8;color:#173751}article{background:white;padding:20px;margin:20px 0;border:1px solid #c6d8e5;border-radius:12px}.pair{display:grid;grid-template-columns:1fr 1fr;gap:24px}section{min-width:0}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}a{color:#165da0}@media(max-width:850px){.pair{grid-template-columns:1fr}}</style>'
          '<h1>Đối chứng khôi phục ngữ cảnh kỳ và đơn vị</h1><p>10 câu mới và 9 hồi quy, khóa trước chấm. Review AI hỗ trợ; chưa phải nghiệm thu human hoặc production.</p>'
          '<p><a href="live_attempt_001/predictions_lock.json">Khóa kết quả</a> · <a href="preregistration.json">Cấu hình đã khóa</a></p>'
          + ''.join(cards) + '</html>')
    print(json.dumps({'status': 'POSTLOCK_REVIEW_PACKS_CREATED', 'documents': len(packs),
                      'paired_cases': sum(map(len, packs.values()))}))


if __name__ == '__main__':
    main()
