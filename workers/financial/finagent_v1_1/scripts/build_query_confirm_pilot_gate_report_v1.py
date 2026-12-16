"""Read-only view of the V2 gate, preserving original model/API outcomes."""
import hashlib
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_confirm_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def esc(value):
    return html.escape(str(value or ''), quote=True)


def main():
    lock = read(RUN / 'predictions_lock.json')
    assert lock['status'] == 'LOCKED_QUERY_CONFIRM_GATE_22'
    assert hashlib.sha256((RUN / 'outcomes.jsonl').read_bytes()).hexdigest() == lock['outcomes_sha256']
    cards = []
    for row in rows(RUN / 'outcomes.jsonl'):
        parts = []
        for name, stage in row['stages'].items():
            decision = stage.get('decision') or {}
            parts.append('<h3>' + esc(name) + ' · ' + esc(decision.get('action', stage.get('operational_error'))) + '</h3>')
            if decision.get('prompt'):
                parts.append('<p><b>Hỏi lại:</b> ' + esc(decision['prompt']) + '</p>')
            if decision.get('options'):
                parts.append('<ul>' + ''.join('<li>' + esc(option['label']) + '</li>' for option in decision['options']) + '</ul>')
            if decision.get('resolved_question'):
                parts.append('<p><b>Yêu cầu tìm kiếm:</b></p><pre>' + esc(decision['resolved_question']) + '</pre>')
            parts.append('<details><summary>Thông tin đã lưu phía server</summary><pre>' + esc(json.dumps(stage.get('server_facts'), ensure_ascii=False, indent=2)) + '</pre></details>')
        cards.append('<article data-group="' + esc(row['group']) + '" data-doc="' + esc(row['document_id']) + '"><h2>' + esc(row['case_id'])
            + '</h2><p class="question">' + esc(row['question']) + '</p><p>' + esc(row['document_id']) + ' · ' + esc(row['group'])
            + ' · ' + str(round(row['wall_seconds'], 2)) + ' giây</p>'
            + ('<p class="error">' + esc(row['setup_error']) + '</p>' if row.get('setup_error') else '') + ''.join(parts) + '</article>')
    body = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>AI và xác nhận căn cứ — kiểm trước tích hợp</title>
<style>:root{font:16px/1.6 system-ui;background:#f2f6fb;color:#17304e}body{max-width:1100px;margin:auto;padding:24px}h1{line-height:1.25}article,.intro{background:white;padding:22px;margin:18px 0;border:1px solid #d3dfeb;border-radius:14px}.question{font-size:1.15rem;font-weight:650}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}details pre{font-size:13px;background:#f7f9fc;padding:12px}.error{color:#8a3128}input,select{font:inherit;padding:9px;border:1px solid #b9cada;border-radius:6px}a{color:#155ca8}article[hidden]{display:none}</style>
<h1>AI kiểm ý định trước tìm nguồn — kiểm trước tích hợp</h1><div class="intro"><p>22 ca: 10 lỗi đã được ghi nhận và 12 ca mới soạn độc lập. Model chạy thật qua API V2; chưa sinh đáp án tài chính trong bộ gate này.</p><p><a href="gate_review.md">Review và quyết định gate</a> · <a href="technical_audit.md">Audit kỹ thuật</a> · <a href="preregistration.json">Tiêu chí đã khóa</a> · <a href="predictions_lock.json">Khóa outputs</a></p><p>Đây là đánh giá lớp hiểu yêu cầu, không phải accuracy đáp án, held-out generalization hoặc human nghiệm thu production. AI/model badge không xác nhận nội dung tài chính đúng.</p></div>
<label>Tìm <input id="q" type="search"></label><label> Nhóm <select id="group"><option value="">Tất cả</option><option>fresh</option><option>regression</option></select></label><label> Tài liệu <select id="doc"><option value="">Tất cả</option><option>sawaco_dev</option><option>acb_dev2</option><option>hpg_dev3</option></select></label><p id="count"></p>
''' + '\n'.join(cards) + '''<script>const cards=Array.from(document.querySelectorAll('article'));function filter(){const q=document.getElementById('q').value.toLocaleLowerCase('vi'),g=document.getElementById('group').value,d=document.getElementById('doc').value;let n=0;for(const c of cards){c.hidden=!!((q&&!c.textContent.toLocaleLowerCase('vi').includes(q))||(g&&c.dataset.group!==g)||(d&&c.dataset.doc!==d));if(!c.hidden)n++;}document.getElementById('count').textContent=n+' / '+cards.length+' ca';}['q','group','doc'].forEach(id=>document.getElementById(id).addEventListener('input',filter));filter();</script></html>'''
    with (RUN / 'index.html').open('x', encoding='utf8') as stream:
        stream.write(body)
    print(json.dumps({'status': 'V2_GATE_WORKBENCH_WRITTEN', 'cases': len(cards)}))


if __name__ == '__main__':
    main()
