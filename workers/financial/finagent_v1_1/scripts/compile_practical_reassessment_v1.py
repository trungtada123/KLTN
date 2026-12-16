"""Compile post-lock practical severity review; never rescore or run retrieval."""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, localcontext, ROUND_HALF_UP
from html import escape
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_reassessment_20261102_b'
OLD = ROOT / 'runs/pilot_finish_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def write(path, value):
    with Path(path).open('x', encoding='utf8', newline='\n') as stream:
        if isinstance(value, str):
            stream.write(value)
        else:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def main():
    for name in ('index.html', 'reassessment_manifest.json', 'hashes.json'):
        assert not (OUT / name).exists(), 'append-only output exists: ' + name
    old_registry = read(OLD / 'locked_hashes.json')
    for name, expected in old_registry['pins'].items():
        assert digest(ROOT / name) == expected, 'prior artifact changed: ' + name
    original = rows(OLD / 'failure_audit/failure_ledger.jsonl')
    rounding = read(OUT / 'rounding/rounding_reassessment.json')
    semantic = rows(OUT / 'semantics/reassessment.jsonl')
    protocol = read(OUT / 'query_rewrite/proposal.json')
    numerical = {row['qa_id']: row for row in rounding['cases']}
    meaning = {row['qa_id']: row for row in semantic}
    assert len(original) == len({r['qa_id'] for r in original}) == 24
    assert len(numerical) == 3 and len(meaning) == 21 and not numerical.keys() & meaning.keys()
    assert {row['qa_id'] for row in original} == numerical.keys() | meaning.keys()
    assert protocol['status'] == 'PROPOSED_EXPERIMENT_NOT_EXECUTED'
    recomputed = 0
    for row in original:
        if row['qa_id'] in numerical:
            case = numerical[row['qa_id']]
            assert case['answer_text'] == row['answer_text'] and not case['runtime_blocked']
            assert case['application_status'] == row['application_status'] == 'ANSWER_DRAFT'
            with localcontext() as ctx:
                ctx.prec = 80
                inputs = {item['input_role']: Decimal(item['value'])
                          for item in row['decimal_recomputation']['canonical_inputs']}
                operation = row['decimal_recomputation']['operation']
                if operation == 'growth_rate':
                    exact = (inputs['current'] - inputs['previous']) / inputs['previous'] * 100
                else:
                    assert operation == 'margin'
                    exact = inputs['profit'] / inputs['revenue'] * 100
                assert exact.quantize(Decimal('.01'), rounding=ROUND_HALF_UP) == Decimal(case['correct_round_2dp'])
                assert abs(Decimal(case['published']) - Decimal(case['correct_round_2dp'])) == Decimal('.01')
            recomputed += 1
        else:
            case = meaning[row['qa_id']]
            assert case['actual_answer_text_unchanged'] == row['answer_text']
            assert case['original_verdict_unchanged'] == row['original_verdict']

    labels = {'scope': 'Sai phạm vi/cơ sở số liệu', 'precision': 'Sai khác độ chính xác nhỏ',
              'partial': 'Thiếu phần / dấu / diễn đạt', 'proof': 'Nội dung đúng, vướng nguồn/citation',
              'abstain': 'Chưa đủ input để trả lời đầy đủ'}
    counts, cards = Counter(), []
    for row in original:
        identity = row['qa_id']
        kind = ('precision' if identity in numerical else 'scope' if row['bucket'] == 'INCORRECT'
                else 'partial' if row['bucket'] == 'PARTIAL'
                else 'proof' if row['bucket'] == 'CORRECT_BUT_INSUFFICIENT_PROOF' else 'abstain')
        counts[kind] += 1
        if kind == 'precision':
            case = numerical[identity]
            critique = ('Đúng operands/kỳ. Đã trả ANSWER_DRAFT, không bị runtime chặn. '
                        f"Công bố {case['published']}%; làm tròn đúng 2 chữ số {case['correct_round_2dp']}%. "
                        'Lỗi nhẹ về độ chính xác, không cùng mức độ với sai phạm vi số liệu.')
            action = case['prospective_pilot_handling']
        else:
            case = meaning[identity]
            critique, action = case['critical_reassessment'], case['recommended_product_action']
        source_quotes = ''.join('<li><code>' + escape(str(item['source_id'])) + '</code> · trang '
            + escape(str(item.get('page'))) + ': <q>' + escape(str(item['quote'])) + '</q></li>'
            for item in row['actual_citation_evidence']) or '<li>Không có citation đã phát.</li>'
        cards.append('<article data-kind="' + kind + '"><h2>' + escape(identity) + '</h2><p class="tag">'
            + escape(labels[kind]) + '</p><p><b>Câu hỏi:</b> ' + escape(row['question']) + '</p>'
            + '<p><b>Đáp án đã khóa:</b> <span class="answer">'
            + escape(row['answer_text'] or '(Từ chối — không có answer_text)') + '</span></p>'
            + '<p><b>Đọc lại:</b> ' + escape(critique) + '</p><p><b>Hướng xử lý:</b> '
            + escape(action) + '</p><details><summary>Citation thực tế và đánh giá cũ được giữ nguyên</summary><ul>'
            + source_quotes + '</ul><p>Verdict cũ: <code>' + escape(row['original_verdict'])
            + '</code>. ' + escape(row['original_rationale']) + '</p></details></article>')
    assert counts == {'scope': 2, 'precision': 3, 'partial': 4, 'proof': 6, 'abstain': 9}
    options = ''.join('<option value="' + key + '">' + escape(value) + ' (' + str(counts[key])
                      + ')</option>' for key, value in labels.items())
    html = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FinAgent — đọc lại 24 trường hợp</title><style>body{margin:0;background:#f3f6fa;color:#18334f;font:16px/1.65 system-ui,sans-serif}main{max-width:1040px;margin:28px auto;padding:22px}h1{font-size:29px;line-height:1.3}h2{font-size:20px;margin:0 0 5px}.notice{background:#e4eefb;border-left:4px solid #165da9;padding:15px 20px}.summary,article{padding:22px;background:white;border:1px solid #d6e0ed;border-radius:10px;margin:18px 0}article[data-kind=scope]{border-left:5px solid #b63b38}article[data-kind=precision]{border-left:5px solid #b78931}.tag{color:#526d88;font-size:14px}p{overflow-wrap:anywhere}.answer{white-space:pre-wrap}a{color:#175eaa}select,input{font:inherit;padding:10px;border:1px solid #9db2ca;border-radius:5px;max-width:100%}.filter{display:flex;gap:12px;flex-wrap:wrap}code{overflow-wrap:anywhere}q{white-space:pre-wrap}li{margin:7px 0}summary{cursor:pointer}details{border-top:1px solid #e0e8ef;padding-top:12px}@media(max-width:650px){main{padding:12px;margin:0}article{padding:15px}}</style>
<main><h1>Đọc lại 24 trường hợp: mức lỗi không giống nhau</h1>
<p class="notice">Đã kiểm lại đáp án/input/citation và tính lại ba tỷ lệ. Đây là review AI hỗ trợ sau prediction lock, chưa phải human nghiệm thu. Không đổi điểm cũ, không sửa pilot hoặc chạy model/API mới.</p>
<section class="summary"><p><b>2</b> sai phạm vi/cơ sở số liệu · <b>3</b> lỗi precision nhỏ · <b>4</b> thiếu phần/dấu/diễn đạt · <b>6</b> nội dung đúng nhưng vướng nguồn/citation · <b>9</b> chưa đủ input.</p>
<p>Ba lỗi precision đều đã được trả dưới dạng bản nháp; không bị runtime chặn. Những nhóm còn lại không tự thành PASS chỉ vì nhẹ hơn lỗi số.</p>
<p><a href="../../docs/pilot_practical_reassessment_20261102.md">Phân tích và quyết định đề xuất</a> · <a href="rounding/rounding_reassessment.md">Ba phép tính</a> · <a href="semantics/report.md">21 trường hợp khác</a> · <a href="query_rewrite/assessment.md">Đánh giá query rewrite</a></p>
<p><b>Query rewrite:</b> đáng thử như một query phụ bên cạnh câu hỏi gốc. Proposal chưa chạy; không có accuracy mới hoặc bảo đảm tăng chất lượng. Không đưa Gold vào query rewriter.</p>
<div class="filter"><select id="kind"><option value="all">Tất cả 24 trường hợp</option>OPTIONS</select><input id="find" placeholder="Tìm ID hoặc câu hỏi" aria-label="Tìm trường hợp"></div><p id="visible"></p></section>
CARDS
<p><a href="reassessment_manifest.json">Manifest đánh giá lại</a> · <a href="hashes.json">Hash registry</a> · <a href="../pilot_finish_20261102_a/index.html">Bàn giao pilot trước</a></p>
<p>FPT chưa mở. Bảng này là artifact đánh giá, không phải nguồn input cho hệ thống trả lời.</p></main>
<script>const cards=[...document.querySelectorAll('article')];function filter(){const kind=document.getElementById('kind').value;const text=document.getElementById('find').value.trim().toLocaleLowerCase('vi');let count=0;for(const card of cards){const show=(kind==='all'||kind===card.dataset.kind)&&card.textContent.toLocaleLowerCase('vi').includes(text);card.hidden=!show;if(show)count++}document.getElementById('visible').textContent=count+' / 24 trường hợp'}document.getElementById('kind').addEventListener('change',filter);document.getElementById('find').addEventListener('input',filter);filter();</script></html>'''
    write(OUT / 'index.html', html.replace('OPTIONS', options).replace('CARDS', '\n'.join(cards)))
    manifest = {'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'PRACTICAL_REASSESSMENT_COMPLETE_NO_RESCORE_NO_RUNTIME_CHANGE',
        'qa_count': 24, 'practical_groups': dict(counts), 'Decimal_recomputations_verified': recomputed,
        'runtime_blocked_rounding_cases': 0, 'original_verdicts_and_answers_verified_unchanged': 24,
        'old_handoff_pins_verified_unchanged': len(old_registry['pins']),
        'new_accuracy_claim': False, 'new_Gemini_calls': 0, 'new_retrieval_runs': 0,
        'FPT_opened': False, 'active_pilot_modified': False, 'human_accepted': False,
        'query_rewrite_status': protocol['status'],
        'proposed_policy_is_not_applied_retroactively': True,
        'main_report': 'docs/pilot_practical_reassessment_20261102.md',
        'source_ledger_sha256': digest(OLD / 'failure_audit/failure_ledger.jsonl'),
        'original_quality_decision_unchanged': 'NO_GO_M2_QUALITY'}
    write(OUT / 'reassessment_manifest.json', manifest)
    for name, expected in old_registry['pins'].items():
        assert digest(ROOT / name) == expected
    files = [p for p in OUT.rglob('*') if p.is_file()]
    files += [Path(__file__), ROOT / 'docs/pilot_practical_reassessment_20261102.md']
    write(OUT / 'hashes.json', {'schema': 'practical_reassessment_hashes_v1', 'self_reference': False,
        'pins': {str(p.relative_to(ROOT)): digest(p) for p in sorted(files)}})
    print(json.dumps({'status': manifest['status'], 'qa_count': 24, 'counts': dict(counts),
        'old_pins_unchanged': len(old_registry['pins']), 'API_calls': 0, 'path': str(OUT / 'index.html')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
