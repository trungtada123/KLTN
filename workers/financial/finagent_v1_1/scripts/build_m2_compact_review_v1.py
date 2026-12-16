"""Post-lock human review artifact; no model, retrieval, or score inference."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
from html import escape
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def create(compiled, output):
    compiled, output = Path(compiled).resolve(), Path(output).resolve()
    assert compiled.parent == output.parent == ROOT / 'runs'
    assert compiled.name.startswith('m2_source_') and output.name.startswith('m2_compact_review_')
    assert not output.exists() and not output.is_symlink()
    lock = json.loads((compiled / 'review_lock.json').read_text(encoding='utf8'))
    assert lock['REVIEW_COMPILED'] and lock['qa_count'] == lock['annotation_count'] == 150
    for name, expected in lock['artifact_pins'].items():
        path = (compiled / name).resolve()
        assert path.is_relative_to(compiled) and sha(path) == expected
    rows = [json.loads(s) for s in (compiled / 'annotations.jsonl').open(encoding='utf8')]
    assert len(rows) == 150 and len({(r['dataset'], r['qa_id']) for r in rows}) == 150
    for row in rows:
        assert row['human_verdict'] is None and row['authority'] == 'AI_ASSISTED_PROVISIONAL'
    # Questions come from the actual terminal record; never invent missing text.
    items, sources = [], {}
    for row in rows:
        actual = row['actual_answer']
        assert actual['question'].strip() and actual['qa_id'] == row['qa_id']
        references = []
        resolved = (actual.get('citation_validation') or {}).get('resolved_citations', [])
        for i, citation in enumerate(actual.get('citations', [])):
            key = row['dataset'] + ':' + citation['source_id']
            quote = citation['quote']
            if key in sources:
                assert sources[key] == quote
            sources[key] = quote
            matches = [c for c in resolved if c.get('citation_index') == i and
                       c.get('source_id') == citation['source_id'] and c.get('quote') == quote]
            locator = {k: matches[0].get(k) for k in ('page', 'pdf_page', 'table_id', 'row', 'col',
                       'cell_id', 'block_id', 'source_document_id', 'locator_precision')} if len(matches) == 1 else None
            references.append({'source_key': key, 'source_id': citation['source_id'],
                'claim_text': citation['claim_text'], 'citation_index': i, 'locator': locator})
        items.append({k: row[k] for k in ('dataset', 'qa_id', 'verdict', 'input_support',
            'citation_support', 'required_source_satisfaction', 'rationale', 'error_types',
            'source_refs', 'input_refs', 'calculation_review')})
        items[-1].update(question=actual['question'], answer_text=actual['answer_text'],
            application_status=actual['status'], request_sha256=actual['request_sha256'],
            citations=references, calculation_trace=actual.get('calculation_trace'),
            structural_errors=row['compiler_structural_errors'])
    data = {'authority': 'AI_ASSISTED_PROVISIONAL', 'human_review_accepted': False,
        'source_review_lock_sha256': sha(compiled / 'review_lock.json'),
        'source_prediction_lock_sha256': lock['generation_prediction_lock_sha256'],
        'items': items, 'sources': sources, 'verdict_counts': dict(Counter(r['verdict'] for r in rows))}
    json_text = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    html = '''<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'none'; connect-src 'none'">
<title>M2 — Review 150 đáp án và nguồn</title><style>
*{box-sizing:border-box}body{font:15px/1.55 system-ui,sans-serif;margin:0;color:#173047;background:#f3f6fa}header{background:#15344e;color:white;padding:22px max(24px,calc((100vw - 1260px)/2))}h1{font-size:24px;margin:0 0 8px}header p{margin:5px 0;max-width:1050px}.bar,main{max-width:1260px;margin:16px auto;padding:0 22px}.bar{display:flex;gap:10px;flex-wrap:wrap;align-items:center}input,select,button{font:inherit;padding:8px 11px;border:1px solid #b5c3cf;border-radius:5px;background:white;color:#173047}button{cursor:pointer}button:hover{background:#e4edf5}input[type=search]{flex:1;min-width:230px}.card{background:white;border:1px solid #cfdae4;border-radius:8px;padding:22px;margin-bottom:20px}.row{display:flex;justify-content:space-between;gap:20px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:22px}h2{font-size:21px;margin:10px 0 16px}h3{font-size:16px;margin:14px 0 6px}.answer{white-space:pre-wrap;background:#eef5fc;border-left:4px solid #3a83b4;padding:16px}.tag{display:inline-block;padding:3px 9px;border-radius:4px;background:#e8eef3;font-weight:600}.CORRECT{background:#d9f0e4;color:#075737}.INCORRECT{background:#fde1e1;color:#8f2020}.PARTIAL{background:#fff1d1;color:#795000}.ABSTAIN{background:#e5e9ef;color:#435368}details{margin:10px 0;border:1px solid #d8e0e7;border-radius:5px;padding:8px 12px}summary{cursor:pointer;font-weight:600}pre{font:13px/1.5 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere;max-height:460px;overflow:auto}.small{font-size:13px;color:#506579}.source{max-height:500px;overflow:auto}.source table{border-collapse:collapse;font-size:13px;width:100%}.source td,.source th{border:1px solid #bbc9d3;padding:5px}.judge{border-top:1px solid #ced9e3;padding-top:14px;margin-top:18px}#empty{display:none} @media(max-width:780px){.grid{grid-template-columns:1fr}.row{display:block}}@media print{header,.bar,.judge{display:none}.card{break-inside:avoid}}
</style></head><body><header><h1>M2 · Kiểm đáp án cùng nguồn</h1><p>150 câu DEV. Review AI là gợi ý, chưa phải nghiệm thu human. Đúng nội dung, đủ nguồn và citation hợp lệ là các tiêu chí riêng.</p><p class="small" style="color:#d6e6f3">Bản xem offline; không gọi API. JSON xuất chỉ là phiếu review tự khai, cần kiểm toàn vẹn trước nghiệm thu.</p></header>
<div class="bar"><select id="ds"><option value="">Mọi tài liệu</option><option>sawaco_dev</option><option>acb_dev2</option><option>hpg_dev3</option></select><select id="verdict"><option value="">Mọi verdict AI</option><option>CORRECT</option><option>PARTIAL</option><option>INCORRECT</option><option>ABSTAIN</option></select><input id="search" type="search" placeholder="Tìm ID hoặc nội dung câu hỏi"><span id="count"></span></div>
<div class="bar"><button id="prev">← Câu trước</button><button id="next">Câu tiếp →</button><input id="reviewer" placeholder="Tên người review"><button id="export">Xuất JSON review</button><span id="saved" class="small"></span></div><main><div id="view"></div><p id="empty">Không có câu khớp bộ lọc.</p></main>
<script id="bundle" type="application/json">__DATA__</script><script>
'use strict';
const data=JSON.parse(document.getElementById('bundle').textContent);let position=0,filtered=data.items;const decisions={};
const el=id=>document.getElementById(id);const node=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
function detail(title,content,parent){const d=node('details');d.append(node('summary',title));d.append(node('pre',typeof content==='string'?content:JSON.stringify(content,null,2)));parent.append(d);return d}
function sourceView(raw,parent){if(!raw.trim().startsWith('<table')){parent.append(node('pre',raw));return}const parsed=new DOMParser().parseFromString(raw,'text/html');const holder=node('div',undefined,'source');const allowed=new Set(['TABLE','TBODY','THEAD','TFOOT','TR','TD','TH','BR']);function safe(n){if(n.nodeType===3)return document.createTextNode(n.textContent);if(n.nodeType!==1||['SCRIPT','STYLE','IFRAME','OBJECT'].includes(n.tagName))return document.createTextNode('');const e=allowed.has(n.tagName)?node(n.tagName.toLowerCase()):node('span');if(['TD','TH'].includes(n.tagName))for(const a of ['rowspan','colspan']){const v=n.getAttribute(a);if(v&&/^\d{1,3}$/.test(v)&&+v>=1&&+v<=200)e.setAttribute(a,v)}for(const c of n.childNodes)e.append(safe(c));return e}for(const n of parsed.body.childNodes)holder.append(safe(n));parent.append(holder)}
function render(){el('view').replaceChildren();el('empty').style.display=filtered.length?'none':'block';el('count').textContent=filtered.length?`${position+1}/${filtered.length} · ${data.items.length} toàn tập`:'0';if(!filtered.length)return;const r=filtered[position],key=r.dataset+':'+r.qa_id,card=node('section',undefined,'card');const top=node('div',undefined,'row');top.append(node('b',r.dataset+' / '+r.qa_id));top.append(node('span',r.verdict,'tag '+r.verdict));card.append(top,node('h2',r.question));const grid=node('div',undefined,'grid'),left=node('div'),right=node('div');left.append(node('h3','Đáp án thực tế'),node('div',r.answer_text||'(Không có đáp án — '+r.application_status+')','answer'));left.append(node('h3','Review AI — chưa human nghiệm thu'),node('p',r.rationale),node('p','Input: '+r.input_support+' · Citation: '+r.citation_support+' · Nguồn được hỏi: '+r.required_source_satisfaction,'small'));detail('Lỗi cấu trúc / calculation axes', {application_status:r.application_status,structural_errors:r.structural_errors,error_types:r.error_types,calculation_review:r.calculation_review,trace:r.calculation_trace},left);detail('Nguồn chuẩn để đối chiếu (reviewer, không phải model input)',r.source_refs,left);detail('Input refs đã kiểm — không khẳng định model đã sử dụng',r.input_refs,left);right.append(node('h3','Citation model thực sự chọn'));r.citations.forEach(c=>{const d=node('details');d.append(node('summary',c.source_id+' · citation '+c.citation_index),node('p','Phát biểu: '+c.claim_text));if(c.locator)detail('Source locator',c.locator,d);d.addEventListener('toggle',()=>{if(d.open&&!d.dataset.loaded){sourceView(data.sources[c.source_key],d);d.dataset.loaded='1'}});right.append(d)});if(!r.citations.length)right.append(node('p','Không có citation.'));grid.append(left,right);card.append(grid);const judge=node('div',undefined,'judge');judge.append(node('h3','Phán quyết của người review'));const select=node('select');for(const v of ['UNREVIEWED','CORRECT','PARTIAL','INCORRECT','ABSTAIN','NEEDS_DISCUSSION'])select.append(node('option',v));select.value=decisions[key]?.verdict||'UNREVIEWED';const notes=node('input');notes.placeholder='Ghi chú / nguồn cần phân xử';notes.style.width='min(100%,650px)';notes.value=decisions[key]?.notes||'';const save=()=>{decisions[key]={dataset:r.dataset,qa_id:r.qa_id,request_sha256:r.request_sha256,verdict:select.value,notes:notes.value};el('saved').textContent=Object.values(decisions).filter(x=>x.verdict!=='UNREVIEWED').length+'/150 đã đánh dấu (nhớ xuất JSON)'};select.addEventListener('change',save);notes.addEventListener('input',save);judge.append(select,document.createTextNode(' '),notes);card.append(judge);el('view').append(card)}
function filter(){const ds=el('ds').value,v=el('verdict').value,q=el('search').value.toLocaleLowerCase('vi');filtered=data.items.filter(r=>(!ds||r.dataset===ds)&&(!v||r.verdict===v)&&(!q||(r.qa_id+' '+r.question).toLocaleLowerCase('vi').includes(q)));position=0;render()}
for(const id of ['ds','verdict'])el(id).addEventListener('change',filter);el('search').addEventListener('input',filter);el('prev').onclick=()=>{if(position>0){position--;render()}};el('next').onclick=()=>{if(position+1<filtered.length){position++;render()}};el('export').onclick=()=>{const reviewer=el('reviewer').value.trim();if(!reviewer){alert('Điền tên người review trước khi xuất.');return}const out={status:'HUMAN_REVIEW_SUBMITTED_FOR_VALIDATION',reviewer_self_declared:reviewer,exported_at:new Date().toISOString(),source_review_lock_sha256:data.source_review_lock_sha256,source_prediction_lock_sha256:data.source_prediction_lock_sha256,human_acceptance_automatically_granted:false,records:data.items.map(r=>decisions[r.dataset+':'+r.qa_id]||{dataset:r.dataset,qa_id:r.qa_id,request_sha256:r.request_sha256,verdict:'UNREVIEWED',notes:''})};const url=URL.createObjectURL(new Blob([JSON.stringify(out,null,2)],{type:'application/json'}));const a=node('a');a.href=url;a.download='m2_human_review.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)};render();
</script></body></html>'''.replace('__DATA__', json_text)
    output.mkdir()
    (output / 'index.html').write_text(html, encoding='utf8')
    (output / 'manifest.json').write_text(json.dumps({'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'M2_OFFLINE_REVIEW_NOT_HUMAN_ACCEPTED', 'qa_count': 150,
        'source_review_lock_sha256': data['source_review_lock_sha256'],
        'source_prediction_lock_sha256': data['source_prediction_lock_sha256'],
        'index_sha256': sha(output / 'index.html'), 'generator_sha256': sha(__file__),
        'human_review_accepted': False, 'API_calls': 0, 'FPT_opened': False,
        'independent_human_review_required': True}, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps({'status': 'COMPACT150_REVIEW_READY', 'bytes': (output / 'index.html').stat().st_size,
                      'sources': len(sources), 'API_calls': 0}))

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compiled', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    create(args.compiled, args.output)
