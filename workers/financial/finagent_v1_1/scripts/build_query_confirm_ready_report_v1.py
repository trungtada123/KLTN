"""Readable report of locked decisions, never regeneration."""
import hashlib
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/query_confirm_release_20261102_a'

def esc(v):
    return html.escape(str(v or ''), quote=True)

def main():
    lock = json.loads((RUN / 'predictions_lock.json').read_text(encoding='utf8'))
    assert hashlib.sha256((RUN / 'outcomes.jsonl').read_bytes()).hexdigest() == lock['outcomes_sha256']
    gate = json.loads((RUN / 'gate_review.json').read_text(encoding='utf8'))
    cards = []
    records = [json.loads(x) for x in (RUN / 'outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    for r in records:
        parts = []
        for name, s in r['stages'].items():
            d = s.get('decision') or {}
            parts += ['<h3>'+esc(name)+' · '+esc(d.get('action',s.get('operational_error')))+'</h3>',
                      '<p>'+esc(d.get('prompt'))+'</p>',
                      '<ul>'+''.join('<li>'+esc(o['label'])+'</li>' for o in d.get('options',[]))+'</ul>',
                      '<pre>'+esc(d.get('resolved_question'))+'</pre>',
                      '<details><summary>Căn cứ lưu phía server</summary><pre>'+esc(json.dumps(s.get('server_facts'),ensure_ascii=False,indent=2))+'</pre></details>']
        cards.append('<article><h2>'+esc(r['case_id'])+'</h2><p><b>'+esc(r['question'])+'</b></p><p>'+esc(r['document_id'])+' · '+esc(r['group'])+'</p>'+''.join(parts)+'</article>')
    text = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Kiểm AI xác nhận ý định V3.2</title>
<style>body{font:16px/1.6 system-ui;color:#15304f;background:#eef3f9;max-width:1050px;margin:auto;padding:24px}article,header{background:white;padding:22px;margin:16px 0;border:1px solid #cbd8e6;border-radius:12px}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}details{background:#f4f7fb;padding:8px}a{color:#155ca8}</style>
<header><h1>AI xác nhận ý định — V3.2</h1><p>4 lỗi phần mềm đã biết + 6 biến thể mới soạn từ nguồn, có ngữ cảnh lịch sử. Model chạy thật qua API, khóa trước review. Đây là kiểm lớp hiểu câu hỏi, chưa phải độ đúng đáp án tài chính hay nghiệm thu human.</p><p>Gate: <b>'''+esc(gate['gate'])+'''</b>. Bản FAIL không được bật thay pilot hiện tại.</p><p><a href="gate_review.md">Kết luận độc lập</a> · <a href="locked_proposal_replay.json">Replay 37 proposal cũ</a> · <a href="preregistration.json">Tiêu chí trước chạy</a> · <a href="predictions_lock.json">Khóa outputs</a></p></header>'''+''.join(cards)+'</html>'
    with (RUN / 'index.html').open('x',encoding='utf8') as f:
        f.write(text)
    print(json.dumps({'status':'LOCKED_REPORT_WRITTEN','cases':len(cards)}))

if __name__ == '__main__':
    main()
