"""Create an escaped read-only comparison after the joint prediction lock."""
import hashlib
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_interpreter_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def esc(value):
    return html.escape(str(value or ''), quote=True)


def main():
    lock = read(RUN / 'predictions_lock.json')
    assert lock['status'] == 'LOCKED_AI_RULES_INTENT_RETRIEVAL'
    assert hashlib.sha256((RUN / 'intent_outcomes.jsonl').read_bytes()).hexdigest() == lock['intent_outcomes_sha256']
    cases = rows(RUN / 'cases.jsonl')
    outcomes = {(row['case_id'], row['arm']): row for row in rows(RUN / 'intent_outcomes.jsonl')}
    retrieval = rows(RUN / 'retrieval_outcomes.jsonl')
    cards = []
    for case in cases:
        columns = []
        for arm, label in (('rules', 'Quy tắc đang dùng'), ('ai', 'AI interpreter lab')):
            outcome = outcomes[case['id'], arm]
            pieces = []
            for stage_name, stage in outcome['stages'].items():
                decision = stage.get('decision') or {}
                status = decision.get('action') or decision.get('status') or stage.get('operational_error')
                pieces.append('<h4>' + esc(stage_name) + ': ' + esc(status) + '</h4>')
                if decision.get('prompt'):
                    pieces.append('<p><b>Hỏi lại:</b> ' + esc(decision['prompt']) + '</p>')
                if decision.get('options'):
                    pieces.append('<ul>' + ''.join('<li>' + esc(option['label']) + '</li>' for option in decision['options']) + '</ul>')
                if decision.get('resolved_question'):
                    pieces.append('<p><b>Query:</b></p><pre>' + esc(decision['resolved_question']) + '</pre>')
                if stage.get('validation_error'):
                    pieces.append('<p class="error">Contract rejected: ' + esc(stage['validation_error']) + '</p>')
                pieces.append('<details><summary>Intent/provenance</summary><pre>' + esc(json.dumps(
                    decision.get('intent', stage.get('server_facts')), ensure_ascii=False, indent=2)) + '</pre></details>')
            hits = [row for row in retrieval if row['case_id'] == case['id'] and row['arm'] == arm]
            for hit_row in hits:
                pieces.append('<details><summary>Top5 thật — ' + esc(hit_row['stage']) + '</summary><ol>')
                for hit in hit_row.get('results', []):
                    pieces.append('<li><b>' + esc(hit.get('chunk_id')) + '</b> · trang ' + esc(hit.get('page'))
                        + '<pre>' + esc(hit.get('content', '')) + '</pre></li>')
                pieces.append('</ol></details>')
            columns.append('<section><h3>' + esc(label) + '</h3><p>Thời gian ca: ' + str(round(outcome['wall_seconds'], 2))
                           + ' giây</p>' + ('<p class="error">' + esc(outcome['setup_error']) + '</p>' if outcome.get('setup_error') else '')
                           + ''.join(pieces) + '</section>')
        cards.append('<article data-doc="' + esc(case['document_id']) + '"><h2>' + esc(case['id']) + ' · ' + esc(case['type'])
            + '</h2><p class="question">' + esc(case['question']) + '</p>'
            + ('<p><b>Câu trước:</b> ' + esc(case['prior_question']) + '</p>' if case.get('prior_question') else '')
            + '<p><b>Kỳ vọng:</b> ' + esc(case['expected_action']) + '</p>'
            + ('<p><b>Người dùng làm rõ:</b> ' + esc(case['resolution_reply']) + '</p>' if case.get('resolution_reply') else '')
            + '<div class="columns">' + ''.join(columns) + '</div></article>')
    document = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>AI vs quy tắc — hiểu câu hỏi</title>
<style>:root{font:16px/1.6 system-ui;color:#18314d;background:#f2f6fa}body{max-width:1400px;margin:auto;padding:24px}h1{line-height:1.25}article,.intro{padding:22px;margin:20px 0;background:#fff;border:1px solid #d4deeb;border-radius:14px}.columns{display:grid;grid-template-columns:1fr 1fr;gap:24px}.columns>section{min-width:0;padding:16px;background:#f8fafc;border-radius:10px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}details pre{max-height:500px;overflow:auto;font-size:13px}.question{font-size:1.2rem;font-weight:650}.error{color:#8c2d20}input,select{padding:10px;font:inherit;border:1px solid #afc3da;border-radius:7px}a{color:#175da6}article[hidden]{display:none}@media(max-width:850px){.columns{grid-template-columns:1fr}}</style>
<h1>AI có hiểu câu hỏi và tìm nguồn tốt hơn không?</h1><div class="intro"><p>30 ca mới × 2 nhánh, outputs khóa trước review. Đây là thí nghiệm DEV nhỏ, không phải accuracy đáp án hoặc nghiệm thu production.</p><p><b>Không cộng proposal bị validator từ chối thành một query hợp lệ.</b> Source-label/header coverage chỉ kiểm bảng/khối chứa nhãn, không chứng minh đủ operands/cell/answer. Query reference cũng không phải Gold.</p><p><a href="review.md">Review ngữ nghĩa độc lập</a> · <a href="independent_evaluation_v1/report.md">Báo cáo evaluator</a> · <a href="experiment_preregistration.json">Preregistration</a> · <a href="predictions_lock.json">Khóa outputs</a></p></div>
<label>Tìm câu <input id="find" type="search"></label> <label>Tài liệu <select id="doc"><option value="">Tất cả</option><option>sawaco_dev</option><option>acb_dev2</option><option>hpg_dev3</option></select></label><p id="count"></p>
''' + '\n'.join(cards) + '''<script>const cards=Array.from(document.querySelectorAll('article'));function filter(){const q=document.getElementById('find').value.toLocaleLowerCase('vi'),d=document.getElementById('doc').value;let n=0;for(const c of cards){c.hidden=!!((q&&!c.textContent.toLocaleLowerCase('vi').includes(q))||(d&&c.dataset.doc!==d));if(!c.hidden)n++;}document.getElementById('count').textContent=n+' / '+cards.length+' ca';}['find','doc'].forEach(id=>document.getElementById(id).addEventListener('input',filter));filter();</script></html>'''
    with (RUN / 'index.html').open('x', encoding='utf8') as stream:
        stream.write(document)
    print(json.dumps({'status': 'WORKBENCH_WRITTEN', 'cases': len(cards), 'intent_records': len(outcomes),
                      'retrieval_records': len(retrieval)}))


if __name__ == '__main__':
    main()
