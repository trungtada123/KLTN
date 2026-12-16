"""Readable, escaped report of locked interpretation diagnostics."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/question_understanding_30_20261102_a'


def load(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def lines(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def escape(value):
    return html.escape(str(value or ''), quote=True)


def main():
    cases = lines(RUN / 'cases.jsonl')
    outcomes = {row['case_id']: row for row in lines(RUN / 'outcomes.jsonl')}
    verdicts = {row['case_id']: row for row in lines(RUN / 'evaluation_independent_v1/case_verdicts.jsonl')}
    lock = load(RUN / 'predictions_lock.json')
    assert hashlib.sha256((RUN / 'outcomes.jsonl').read_bytes()).hexdigest() == lock['outcomes_sha256']
    cards = []
    for case in cases:
        outcome, verdict = outcomes[case['id']], verdicts[case['id']]
        decision = outcome.get('decision') or {}
        prior = outcome.get('prior') or {}
        code = '<span class="badge">' + escape(verdict['verdict']) + '</span>'
        options = ''.join('<li>' + escape(option['label']) + '</li>' for option in decision.get('options', []))
        fields = {
            'Câu trước': case.get('prior_question', 'Không có'),
            'Ý định cần giữ': json.dumps(case.get('semantic_expectations', {}), ensure_ascii=False, indent=2),
            'Kỳ vọng': case['expected_action'],
            'Quyết định thực tế': decision.get('action', outcome.get('setup_error', 'Không có')),
            'Câu hỏi làm rõ': decision.get('prompt', 'Không hỏi lại'),
            'Câu thực sự sẽ gửi vào retrieval': decision.get('resolved_question', 'Chưa gửi; không chạy retrieval trong lượt kiểm này'),
            'Nguyên nhân theo evaluator': ', '.join(verdict['errors']) or 'Không phát hiện lỗi theo tiêu chí này',
            'Căn cứ kỳ vọng': case['rationale'],
        }
        detail = ''.join('<dt>' + escape(k) + '</dt><dd><pre>' + escape(v) + '</pre></dd>' for k, v in fields.items())
        metadata = json.dumps({'current': outcome.get('server_facts'), 'prior': prior.get('server_facts')}, ensure_ascii=False, indent=2)
        cards.append('<article data-doc="' + escape(case['document_id']) + '" data-verdict="' + escape(verdict['verdict']) + '">'
            '<h2>' + escape(case['id']) + ' ' + code + '</h2><p class="question">' + escape(case['question']) + '</p>'
            '<p class="muted">' + escape(case['document_id']) + ' · ' + escape(case['type']) + '</p><dl>' + detail + '</dl>'
            + ('<p>Gợi ý người dùng nhận được:</p><ul>' + options + '</ul>' if options else '')
            + '<details><summary>Metadata đã lưu và lịch sử thiết lập</summary><pre>' + escape(metadata) + '</pre></details></article>')
    body = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>30 câu hỏi tự nhiên — chẩn đoán làm rõ</title><style>
:root{color-scheme:light;font:16px/1.6 system-ui,sans-serif;color:#17304f;background:#f2f6fb}body{max-width:1100px;margin:auto;padding:28px}h1{line-height:1.25}h2{font-size:1.1rem}.intro,article{background:white;border:1px solid #d6e0ec;border-radius:14px;padding:22px;margin:18px 0}.muted{color:#51667d}.question{font-size:1.15rem;font-weight:650}.badge{font:600 .75rem system-ui;background:#e8edf4;padding:5px 10px;border-radius:12px}dt{font-weight:650;margin-top:12px}dd{margin:4px 0 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;margin:0}details pre{font:13px/1.5 ui-monospace,monospace;padding:14px;background:#f4f7fb}input,select{font:inherit;padding:10px;border:1px solid #b9cada;border-radius:7px;margin:4px}table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:9px;border-bottom:1px solid #d8e2eb}a{color:#1459a2}button{font:inherit}article[hidden]{display:none}
</style><h1>30 câu hỏi tự nhiên: hệ thống hỏi lại đúng lúc chưa?</h1>
<div class="intro"><p><b>Mẫu chẩn đoán soạn mới, không phải log người dùng thật hoặc accuracy production.</b> Tập trung vào lợi nhuận, kỳ và hội thoại trên 3 báo cáo DEV. Không gọi Gemini, không chạy retrieval hay sinh đáp án tài chính.</p>
<table><tr><th>Nhóm</th><th>Điều quan sát được</th></tr><tr><td>12 câu rõ</td><td>12 câu đi thẳng SEARCH; 1 ca có metadata kỳ sai dù câu gửi tìm kiếm giữ nguyên.</td></tr><tr><td>12 câu mơ hồ</td><td>3 câu hỏi lại đúng; 9 câu chưa được làm rõ.</td></tr><tr><td>6 câu nối tiếp</td><td>5 câu làm rơi ngữ cảnh; 1 ca bị chặn bởi câu hỏi làm rõ không cần thiết ở bước trước.</td></tr></table>
<p>Evaluator nghiêm ngặt: 14 PASS, 15 FAIL, 1 BLOCKED_SETUP. Đây là review tự động/AI hỗ trợ; không phải nghiệm thu human. Lỗi metadata khác với lỗi câu hỏi thực sự gửi đi, và chưa thể suy ra đáp án tài chính sai.</p>
<p><a href="review.md">Review độc lập</a> · <a href="evaluation_independent_v1/report.md">Bảng chấm tự động</a> · <a href="preregistration.json">Preregistration</a> · <a href="predictions_lock.json">Khóa outputs</a></p></div>
<label>Tìm câu <input id="search" type="search" placeholder="Từ khóa hoặc mã ca"></label><label>Tài liệu <select id="document"><option value="">Tất cả</option><option>sawaco_dev</option><option>acb_dev2</option><option>hpg_dev3</option></select></label><label>Verdict <select id="verdict"><option value="">Tất cả</option><option>PASS</option><option>FAIL</option><option>BLOCKED_SETUP</option></select></label><p id="count"></p>
''' + '\n'.join(cards) + '''<script>
const cards=Array.from(document.querySelectorAll('article'));function filter(){const q=document.getElementById('search').value.toLocaleLowerCase('vi'),d=document.getElementById('document').value,v=document.getElementById('verdict').value;let shown=0;for(const card of cards){card.hidden=!!((q&&!card.textContent.toLocaleLowerCase('vi').includes(q))||(d&&card.dataset.doc!==d)||(v&&card.dataset.verdict!==v));if(!card.hidden)shown++;}document.getElementById('count').textContent=shown+' / '+cards.length+' ca';}['search','document','verdict'].forEach(id=>document.getElementById(id).addEventListener('input',filter));filter();
</script></html>'''
    with (RUN / 'index.html').open('x', encoding='utf8') as stream:
        stream.write(body)
    print(json.dumps({'status': 'REPORT_WRITTEN', 'cards': len(cards)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
