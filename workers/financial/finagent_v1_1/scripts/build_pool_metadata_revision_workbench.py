"""Workbench offline năm nhánh từ predictions/evaluation đã khóa."""
from pathlib import Path
import json
import sys

OWN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(OWN/'scripts'))
import run_pool_metadata_revision_v2 as runner
from run_context_retrieval_experiment_v1 import read,write,sha,verify_artifacts
from build_context_retrieval_workbench import source_html

PAGE='''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'none'; connect-src 'none'"><title>FinAgent · metadata revision</title><style>
*{box-sizing:border-box}body{margin:0;background:#f2f5f8;color:#1b2c3e;font:15px system-ui}header{background:#142d46;color:white;padding:20px}h1{font-size:22px;margin:0 0 8px}.tools{display:flex;gap:8px;padding:12px;background:white;position:sticky;top:0;z-index:2;border-bottom:1px solid #c6d4df}select,input,button{font:inherit;padding:8px;border:1px solid #aebfcc;border-radius:5px}input{flex:1;min-width:140px}main{max-width:1800px;margin:auto;padding:20px}.notice{background:#fff2d5;padding:12px;line-height:1.6}.cols{display:grid;grid-template-columns:1fr 1fr;gap:16px}.card,details.panel{background:white;border:1px solid #c8d7e3;border-radius:7px;padding:14px;margin:12px 0}.source{overflow:auto;max-height:430px}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #becfde;padding:7px;vertical-align:top}th{background:#e9f0f7}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px ui-monospace,monospace;line-height:1.5}summary{cursor:pointer}#question{font-size:20px;line-height:1.6}.rank{font-size:13px;color:#375a77;margin:8px 0}.ctx{padding:9px;background:#eff4f8;margin:8px 0}.badge{display:inline-block;padding:6px 10px;background:#e5edf6;border-radius:5px;margin-right:8px}.LOSS{background:#ffe0de}.GAIN{background:#ddf3e4}@media(max-width:900px){.cols{grid-template-columns:1fr}.tools{flex-wrap:wrap}}
</style><header><h1>FinAgent · sửa cột kỳ / dòng–cột</h1>Workbench nghiên cứu · 150 câu, năm nhánh đã khóa · không sinh đáp án</header>
<div class="tools"><select id="dataset"></select><select id="leftArm"></select><select id="rightArm"></select><select id="change"><option value="">Mọi thay đổi</option><option>GAIN</option><option>LOSS</option><option>UNCHANGED</option></select><input id="filter" placeholder="ID hoặc câu hỏi"><select id="qa"></select><button id="prev">←</button><button id="next">→</button></div><main>
<p class="notice">Giữ nguyên embedding, pool, K và trọng số. Gold chỉ dùng chấm sau khóa; các badge là canonical coverage, không phải accuracy đáp án. Context cùng trang phục vụ review, chưa tự chứng minh ownership metadata. HPG human review pending. Đây chưa phải service production.</p>
<details class="panel"><summary>Metric và quyết định đã khóa</summary><pre id="metrics"></pre></details><h2 id="question"></h2><p id="identity"></p><div id="badges"></div><div class="cols"><section><h2 id="leftTitle"></h2><div id="left"></div></section><section><h2 id="rightTitle"></h2><div id="right"></div></section></div>
<details class="panel"><summary>Toàn bộ pool và điểm nguồn của nhánh bên phải</summary><pre id="pool"></pre></details></main><script type="application/json" id="payload">__PAYLOAD__</script><script>
'use strict';const D=JSON.parse(document.getElementById('payload').textContent),$=id=>document.getElementById(id);let rows=[];
function n(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;}function opts(e,items){e.replaceChildren();for(const [value,text]of items){const o=n('option',text);o.value=value;e.append(o);}}
opts($('dataset'),Object.keys(D.datasets).map(x=>[x,x]));for(const id of ['leftArm','rightArm'])opts($(id),D.arms.map(x=>[x,x]));$('leftArm').value='witness_v1';$('rightArm').value=D.selected||'combined';$('metrics').textContent=JSON.stringify(D.summary,null,2);
function verdict(r){const l=r.metrics[$('leftArm').value],p=r.metrics[$('rightArm').value];return p>l?'GAIN':p<l?'LOSS':'UNCHANGED';}
function list(){const text=$('filter').value.toLocaleLowerCase('vi'),c=$('change').value;rows=D.datasets[$('dataset').value].rows.filter(r=>(r.qa_id+' '+r.question).toLocaleLowerCase('vi').includes(text)&&(!c||verdict(r)===c));opts($('qa'),rows.map((r,i)=>[String(i),r.qa_id+' · '+verdict(r)]));show();}
function show(){const r=rows[Number($('qa').value)],ds=D.datasets[$('dataset').value];for(const side of ['left','right'])$(side).replaceChildren();$('badges').replaceChildren();$('question').textContent=r?r.question:'Không có câu phù hợp';$('identity').textContent=r?r.qa_id+' · '+$('dataset').value+' · '+ds.source_document_id:'';$('pool').textContent='';if(!r)return;
for(const [side,armId]of [['left','leftArm'],['right','rightArm']]){const arm=$(armId).value;$(side+'Title').textContent=arm;$('badges').append(n('span',arm+' · Complete@5 '+r.metrics[arm],'badge'));for(const h of r.hits[arm]){const c=ds.chunks[h.chunk_id],card=n('article',undefined,'card');card.append(n('b','#'+h.rank+' · '+h.chunk_id+' · Trang '+c.page));const proof=(r.traces[arm]||[]).find(x=>x.chunk_id===h.chunk_id);card.append(n('div',proof?'Pool '+proof.original_rank+' → '+proof.reranked_rank+' · RRF '+h.score+' · Δ '+proof.source_score_delta:'RRF '+h.score,'rank'));const view=n('div',undefined,'source');view.innerHTML=c.safe_html;card.append(view);const raw=n('details');raw.append(n('summary','Canonical C1 nguyên văn'),n('pre',c.content));card.append(raw);if(proof){const why=n('details');why.append(n('summary','Source witness / điều kiện bonus'),n('pre',JSON.stringify(proof,null,2)));card.append(why);}const context=n('details');context.append(n('summary','Context cùng trang · '+c.context.length+' records'));for(const s of c.context){const box=n('div',undefined,'ctx');box.append(n('b',s.source_unit_id+' · Trang '+s.page),n('pre',s.quote));context.append(box);}card.append(context);$(side).append(card);}}
$('badges').append(n('span',verdict(r),'badge '+verdict(r)));$('pool').textContent=JSON.stringify(r.traces[$('rightArm').value]||'Control: RRF gốc',null,2);}
for(const id of ['dataset','leftArm','rightArm','change'])$(id).addEventListener('change',list);$('filter').addEventListener('input',list);$('qa').addEventListener('change',show);for(const [id,delta]of [['prev',-1],['next',1]])$(id).addEventListener('click',()=>{if(rows.length){$('qa').value=String((Number($('qa').value)+delta+rows.length)%rows.length);show();}});list();
</script></html>'''


def encode_payload(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')


def build(run,output):
    run,output=Path(run).resolve(),Path(output).resolve()
    if output.exists() or output.parent!=OWN/'runs' or not output.name.startswith('pool_metadata_workbench_'):
        raise ValueError('append-only workbench boundary')
    _,pr,payload=runner.load(run);lock=read(run/'prediction_lock.json')
    if not lock.get('all150_all5_arms_before_Gold'):raise ValueError('750 joint lock required')
    verify_artifacts(run,lock['artifact_pins']);runner.validate_matrix(lock['predictions'],payload)
    root=run/'evaluation';el=read(root/'evaluation_lock.json')
    assert el['source_prediction_lock_sha256']==sha(run/'prediction_lock.json');verify_artifacts(root,el['artifact_pins'])
    summary=read(root/'summary.json');metrics={(r['dataset'],r['arm'],r['qa_id']):r['CompleteCoverage@5']
        for r in read(root/'per_question.jsonl',True)}
    result={'datasets':{},'arms':list(runner.ARMS),'summary':summary,'selected':summary['gate']['selected_research_arm']}
    for ds,data in payload['datasets'].items():
        contexts={r['chunk_id']:r['items'] for r in data['context_proofs']}
        chunks={c['chunk_id']:{'page':c['page'],'content':c['content'],'safe_html':source_html(c['content']),
            'context':contexts[c['chunk_id']]} for c in data['chunks']}
        preds={a:read(run/f'predictions/{ds}/{a}/raw_top5.jsonl',True) for a in runner.ARMS}
        traces={a:read(run/f'predictions/{ds}/{a}/full_pool_trace.jsonl',True) for a in runner.ARMS if a!='control'}
        rows=[]
        for i,q in enumerate(data['questions']):
            row={**q,'hits':{},'traces':{},'metrics':{}}
            for arm in runner.ARMS:
                p=preds[arm][i];assert p['qa_id']==q['qa_id'] and p['question']==q['question']
                row['hits'][arm]=[{k:h[k] for k in ('rank','chunk_id','score')} for h in p['results']]
                row['metrics'][arm]=metrics[ds,arm,q['qa_id']]
                if arm!='control':
                    t=traces[arm][i];assert t['qa_id']==q['qa_id']
                    row['traces'][arm]=[{k:v for k,v in r.items() if k!='source_metadata'} for r in t['trace']]
            rows.append(row)
        result['datasets'][ds]={'source_document_id':data['source_document_id'],'chunks':chunks,'rows':rows}
    encoded=encode_payload(result)
    output.mkdir()
    with (output/'index.html').open('x',encoding='utf8') as f:f.write(PAGE.replace('__PAYLOAD__',encoded))
    write(output/'manifest.json',{'status':'OFFLINE_750_RECORD_METADATA_REVISION_REVIEW','qa_count':150,'arm_records':750,
        'prediction_lock_sha256':sha(run/'prediction_lock.json'),'evaluation_lock_sha256':sha(root/'evaluation_lock.json'),
        'html_sha256':sha(output/'index.html'),'new_API_calls':0,'source_html_sanitized':True,'production_promoted':False})
    return {'workbench':str(output/'index.html'),'qa_count':150,'arm_records':750}


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--run',required=True);p.add_argument('--output',required=True)
    a=p.parse_args();print(build(a.run,a.output))
