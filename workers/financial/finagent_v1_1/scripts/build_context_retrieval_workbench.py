"""Workbench offline sau joint lock: query, hai Top5 và exact source context."""
import argparse
from html import escape
from html.parser import HTMLParser
import hashlib
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / 'scripts'))
from run_context_retrieval_experiment_v1 import local, read, sha, verify_artifacts, write


class SourceTable(HTMLParser):
    ALLOWED = {'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'br'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style'}:
            self.skip += 1
        if self.skip:
            return
        if tag in self.ALLOWED:
            safe = ''.join(f' {k}="{v}"' for k, v in attrs
                           if k in {'rowspan', 'colspan'} and isinstance(v, str) and v.isdigit() and 1 <= int(v) <= 100)
            self.parts.append('<' + tag + safe + '>')

    def handle_endtag(self, tag):
        if tag in {'script', 'style'} and self.skip:
            self.skip -= 1
            return
        if not self.skip and tag in self.ALLOWED and tag != 'br':
            self.parts.append('</' + tag + '>')

    def handle_data(self, text):
        if not self.skip:
            self.parts.append(escape(text))


def source_html(text):
    parser = SourceTable()
    parser.feed(text)
    parser.close()
    return ''.join(parser.parts)


PAGE = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FinAgent · kiểm retrieval</title><style>
*{box-sizing:border-box}body{margin:0;font:15px system-ui;background:#f4f6fa;color:#1c2b3b}header{padding:18px 24px;background:#13263b;color:white}h1{font-size:20px;margin:0 0 7px}small{opacity:.8}.toolbar{padding:16px;display:flex;gap:12px;background:white;position:sticky;top:0;border-bottom:1px solid #ccd5df}input,select,button{font:inherit;padding:9px;border:1px solid #b6c3d0;border-radius:6px}input{flex:1}main{padding:20px;max-width:1700px;margin:auto}#question{font-size:19px;line-height:1.5}.columns{display:grid;grid-template-columns:1fr 1fr;gap:20px}.arm{min-width:0}.card{background:white;border:1px solid #d4dee8;border-radius:8px;padding:16px;margin:12px 0}.label{font-weight:650;color:#245b87}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:13px ui-monospace,monospace;line-height:1.5}.table{overflow:auto;max-height:450px}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #c8d3de;padding:7px;vertical-align:top}th{background:#edf3f8}.context{background:#f4f7fa;padding:10px;margin:9px 0}.notice{color:#5b4824;background:#fff5dc;padding:12px;border-radius:6px}summary{cursor:pointer}#metrics{font-size:13px}button{cursor:pointer}details{margin-top:10px}@media(max-width:850px){.columns{grid-template-columns:1fr}.toolbar{flex-wrap:wrap}}
</style><header><h1>FinAgent · query → hai Top5 → nguồn</h1><small>WORKBENCH NGHIÊN CỨU · chỉ đọc outputs đã khóa · không tạo đáp án · không phải service đã promote</small></header>
<div class="toolbar"><select id="dataset"></select><input id="filter" placeholder="Tìm theo ID hoặc câu hỏi"><select id="qa"></select><button id="previous">←</button><button id="next">→</button></div>
<main><p class="notice">Control chỉ index C1 gốc; candidate index thêm context cùng trang. Panel context của cả hai nhánh là nguồn hỗ trợ reviewer, không phải citation do LLM phát. Cùng trang chưa chứng minh metadata thuộc từng bảng; có bảng Gold chưa đồng nghĩa đủ ý nghĩa trả lời.</p><details><summary>Metric retrieval đã khóa</summary><pre id="metrics"></pre></details><h2 id="question"></h2><p id="identity"></p><div class="columns"><section class="arm"><h2>Control · C1 gốc</h2><div id="control"></div></section><section class="arm"><h2>Candidate · index thêm context</h2><div id="source_context"></div></section></div></main>
<script type="application/json" id="payload">__PAYLOAD__</script><script>
'use strict';const DATA=JSON.parse(document.getElementById('payload').textContent),$=id=>document.getElementById(id);let current=[];
function node(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;}
function options(select,rows){select.replaceChildren();for(const [value,text] of rows){const o=node('option',text);o.value=value;select.append(o);}}
options($('dataset'),[...new Set(DATA.rows.map(r=>r.dataset))].map(x=>[x,x]));$('metrics').textContent=JSON.stringify(DATA.metrics,null,2);
function list(){const q=$('filter').value.toLocaleLowerCase('vi');current=DATA.rows.filter(r=>r.dataset===$('dataset').value&&(r.qa_id+' '+r.question).toLocaleLowerCase('vi').includes(q));options($('qa'),current.map((r,i)=>[String(i),r.qa_id]));show();}
function show(){const r=current[Number($('qa').value)];for(const arm of ['control','source_context'])$(arm).replaceChildren();$('question').textContent=r?r.question:'Không có câu phù hợp';$('identity').textContent=r?r.qa_id+' · '+r.dataset+' · '+r.source_document_id:'';if(!r)return;
for(const arm of ['control','source_context'])for(const hit of r[arm]){const c=node('article',undefined,'card');c.append(node('div','#'+hit.rank+' · '+hit.chunk_id+' · Trang '+hit.page,'label'),node('small','RRF score: '+hit.score));const view=node('div',undefined,'table');view.innerHTML=hit.safe_source_html;c.append(view);
const raw=node('details');raw.append(node('summary','Nguyên canonical C1'),node('pre',hit.content));c.append(raw);const ctx=node('details');ctx.append(node('summary','Context nguồn cùng trang · '+hit.context.length+' records'));for(const s of hit.context){const block=node('div',undefined,'context');block.append(node('b',s.source_unit_id+' · Trang '+s.page),node('pre',s.quote));ctx.append(block);}c.append(ctx);$(arm).append(c);}}
$('dataset').addEventListener('change',list);$('filter').addEventListener('input',list);$('qa').addEventListener('change',show);for(const [id,delta] of [['previous',-1],['next',1]])$(id).addEventListener('click',()=>{if(current.length){$('qa').value=String((Number($('qa').value)+delta+current.length)%current.length);show();}});list();
</script></html>'''


def build(run, output):
    run, output = local(run), local(output)
    if output.exists() or output.parent != OWN / 'runs' or not output.name.startswith('retrieval_workbench_'):
        raise ValueError('append-only workbench output boundary')
    lock = read(run / 'prediction_lock.json')
    if not lock.get('PREDICTIONS_LOCKED') or not lock.get('all_datasets_all_arms_before_gold'):
        raise ValueError('joint prediction lock required')
    verify_artifacts(run, lock['artifact_pins'])
    payload = read(run / 'prepared.json')
    summary = read(run / 'evaluation/summary.json')
    eval_lock = read(run / 'evaluation/evaluation_lock.json')
    if eval_lock.get('source_prediction_lock_sha256') != sha(run / 'prediction_lock.json'):
        raise ValueError('evaluation does not belong to this prediction lock')
    verify_artifacts(run / 'evaluation', eval_lock['artifact_pins'])
    rows = []
    for ds, data in payload['datasets'].items():
        proofs = {r['chunk_id']: r for r in data['context_proofs']}
        by_arm = {arm: {r['qa_id']: r for r in read(run / 'predictions' / ds / arm / 'raw_top5.jsonl', True)}
                  for arm in ('control', 'source_context')}
        for q in data['questions']:
            row = {**q, 'dataset': ds, 'source_document_id': data['source_document_id']}
            for arm, items in by_arm.items():
                row[arm] = [{**r, 'safe_source_html': source_html(r['content']),
                             'context': proofs[r['chunk_id']]['items']} for r in items[q['qa_id']]['results']]
            rows.append(row)
    encoded = json.dumps({'rows': rows, 'metrics': summary}, ensure_ascii=False).replace('<', '\\u003c')
    output.mkdir()
    with (output / 'index.html').open('x', encoding='utf8') as f:
        f.write(PAGE.replace('__PAYLOAD__', encoded))
    write(output / 'manifest.json', {'status': 'OFFLINE_LOCKED_RETRIEVAL_REVIEW_NOT_PRODUCTION',
        'qa_count': len(rows), 'source_prediction_lock_sha256': sha(run / 'prediction_lock.json'),
        'source_evaluation_lock_sha256': sha(run / 'evaluation/evaluation_lock.json'),
        'html_sha256': sha(output / 'index.html'), 'Gold_content_reads': 0, 'model_calls': 0,
        'untrusted_source_html_sanitized': True, 'service_promoted': False})
    return {'qa_count': len(rows), 'workbench': str(output / 'index.html')}


if __name__ == '__main__':
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--run', required=True)
    args.add_argument('--output', required=True)
    a = args.parse_args()
    print(json.dumps(build(a.run, a.output), ensure_ascii=False))
