"""Offline query -> fixed-pool control/witness rerank Top5 -> canonical sources.

Post-lock oracle labels are review-only and never fed into the reranker.
"""
import argparse
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(OWN / 'scripts'))
from build_context_retrieval_workbench import source_html
from run_context_retrieval_experiment_v1 import local, read, sha, verify_artifacts, write

ARMS = ('control', 'witness_rerank')
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
SOURCE_LOCK_SHA256 = 'f7ae5c79999d45e52d069ee3e1434c0a5097950a17d3cdffd8a6a35a12d81b47'


def require(ok, message):
    if not ok:
        raise ValueError('POOL_RERANK_WORKBENCH: ' + message)


def verify_inputs(run, audit):
    lock = read(run / 'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('all150_before_Gold_evaluation') is True
            and lock.get('qa_count') == 150 and lock.get('Gold_reads_before_lock') == 0,
            'joint 150-QA pre-Gold prediction lock required')
    verify_artifacts(run, lock['artifact_pins'])
    require(lock['preregistration_sha256'] == sha(run / 'preregistration.json')
            and lock['prepared_lock_sha256'] == sha(run / 'prepared_lock.json'), 'joint lock chain drift')
    prepared_lock = read(run / 'prepared_lock.json')
    require(prepared_lock.get('PREPARED_INPUTS_LOCKED') is True and prepared_lock.get('qa_count') == 150,
            'prepared lock incomplete')
    verify_artifacts(run, prepared_lock['artifact_pins'])
    prereg = read(run / 'preregistration.json')
    require(prereg.get('source_prediction_lock_sha256') == SOURCE_LOCK_SHA256
            and prereg.get('ceiling_oracle_not_in_prediction_inputs') is True, 'source/oracle boundary differs')
    matrix = lock['predictions']
    require(len(matrix) == 6 and {(r['dataset'], r['arm']) for r in matrix}
            == {(d, a) for d in DATASETS for a in ARMS}, 'joint arm matrix incomplete')
    for row in matrix:
        path = run / row['path']
        require(sha(path) == row['sha256'], 'prediction matrix hash drift')
        checkpoint = read(path.parent / 'checkpoint_lock.json')
        require(checkpoint.get('PREDICTIONS_LOCKED') is True and checkpoint.get('qa_count') == 50,
                'checkpoint lock incomplete')
        verify_artifacts(path.parent, checkpoint['artifact_pins'])
    evaluation = run / 'evaluation'
    eval_lock = read(evaluation / 'evaluation_lock.json')
    require(eval_lock.get('source_prediction_lock_sha256') == sha(run / 'prediction_lock.json'),
            'evaluation does not belong to prediction lock')
    verify_artifacts(evaluation, eval_lock['artifact_pins'])
    audit_lock = read(audit / 'audit_lock.json')
    require(audit_lock.get('source_prediction_lock_sha256') == SOURCE_LOCK_SHA256,
            'pool audit belongs to a different source')
    verify_artifacts(audit, audit_lock['artifact_pins'])
    access = read(run / 'access_log.json')
    require(access.get('Gold_content_reads') == 0 and access.get('denied_events') == []
            and access.get('embeddings_or_API_calls') == 0 and access.get('FPT_opened') is False,
            'prediction isolation differs')
    return {'source_prediction_lock_sha256': sha(run / 'prediction_lock.json'),
            'source_evaluation_lock_sha256': sha(evaluation / 'evaluation_lock.json'),
            'pool_audit_lock_sha256': sha(audit / 'audit_lock.json'),
            'inherited_control_source_lock_sha256': SOURCE_LOCK_SHA256,
            'joint_artifact_pins_verified': len(lock['artifact_pins'])}


def unique(rows, key, label):
    values = {r[key]: r for r in rows}
    require(len(values) == len(rows), 'duplicate ' + label)
    return values


def make_rows(prepared, predictions, traces, oracle_rows, changes):
    """Compose review payload only; no ranking or Gold access occurs here."""
    oracle = unique(oracle_rows, 'qa_id', 'oracle QA')
    paired = unique(changes, 'qa_id', 'paired QA')
    rows = []
    require(tuple(prepared['datasets']) == DATASETS, 'prepared dataset matrix/order differs')
    for dataset, data in prepared['datasets'].items():
        questions = data['questions']
        require(len(questions) == 50 and len({q['qa_id'] for q in questions}) == 50, 'exact 50 questions required')
        ids = [q['qa_id'] for q in questions]
        by_arm = {}
        for arm in ARMS:
            require([r['qa_id'] for r in predictions[dataset][arm]] == ids, 'prediction QA order differs')
            by_arm[arm] = unique(predictions[dataset][arm], 'qa_id', arm)
        require([r['qa_id'] for r in traces[dataset]] == ids, 'trace QA order differs')
        by_trace = unique(traces[dataset], 'qa_id', 'trace')
        proofs = unique(data['context_proofs'], 'chunk_id', 'source proof')
        chunks = unique(data['chunks'], 'chunk_id', 'canonical chunk')
        for question in questions:
            qid = question['qa_id']
            require(qid in oracle and qid in paired and oracle[qid]['dataset'] == dataset
                    and paired[qid]['dataset'] == dataset, 'oracle/change matrix differs')
            require(oracle[qid]['question'] == question['question'] == paired[qid]['question'], 'review question drift')
            pool = data['pools'][qid]
            pool_ids = [item['chunk_id'] for item in pool]
            require(5 <= len(pool_ids) <= 40 and len(set(pool_ids)) == len(pool_ids), 'fixed unique pool differs')
            full_trace = by_trace[qid]
            ranked_ids = [item['chunk_id'] for item in full_trace['ranking']]
            require(len(ranked_ids) == len(pool_ids) and set(ranked_ids) == set(pool_ids),
                    'rerank is not a fixed-pool permutation')
            proof_rows = full_trace['trace']
            require(isinstance(proof_rows, list) and [p['chunk_id'] for p in proof_rows] == ranked_ids,
                    'rerank proof/ranking order differs')
            trace_map = unique(proof_rows, 'chunk_id', 'rerank proof')
            for rank, cid in enumerate(ranked_ids, 1):
                proof = trace_map[cid]
                require(proof['original_rank'] == pool_ids.index(cid) + 1 and proof['reranked_rank'] == rank,
                        'pool/rerank proof rank differs')
            row = {**question, 'dataset': dataset, 'source_document_id': data['source_document_id'],
                   'change': paired[qid]['change'], 'paired_canonical_evaluation_only': paired[qid],
                   'oracle_evaluation_only': {'classification': oracle[qid]['classification'],
                       'coverage': oracle[qid]['coverage'],
                       'exact_at_most5_set_cover': oracle[qid]['exact_at_most5_set_cover'],
                       'evidence': oracle[qid]['evidence'], 'not_a_reranker_input': True},
                   'full_pool_trace': proof_rows}
            for arm in ARMS:
                source = by_arm[arm][qid]
                require(source['question'] == question['question'], 'prediction question drift')
                hits = source['results']
                require(len(hits) == 5 and [h['rank'] for h in hits] == list(range(1, 6)), 'ordered Top5 differs')
                require([h['chunk_id'] for h in hits] == (pool_ids[:5] if arm == 'control' else ranked_ids[:5]),
                        'Top5 does not match locked pool/rerank prefix')
                row[arm] = []
                for hit in hits:
                    cid = hit['chunk_id']
                    require(cid in chunks and cid in proofs and hit['content'] == chunks[cid]['content']
                            and hit['page'] == chunks[cid]['page'], 'canonical result/proof differs')
                    row[arm].append({**hit, 'safe_source_html': source_html(hit['content']),
                        'context': proofs[cid]['items'], 'rerank_proof': trace_map[cid]})
            rows.append(row)
    require(len(rows) == 150 and len(oracle) == len(paired) == 150, 'exact 150-QA review matrix required')
    return rows


PAGE = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'">
<title>FinAgent · fixed pool witness rerank</title><style>
*{box-sizing:border-box}body{margin:0;font:15px system-ui;background:#f2f5f8;color:#1d2c3e}header{padding:18px 24px;background:#142d46;color:white}h1{font-size:21px;margin:0 0 6px}small{opacity:.85}.toolbar{position:sticky;top:0;z-index:3;display:flex;gap:8px;padding:13px;background:white;border-bottom:1px solid #bdcbd8}select,input,button{font:inherit;padding:8px;border:1px solid #aebdcc;border-radius:6px}input{flex:1;min-width:160px}button{cursor:pointer}main{max-width:1800px;margin:auto;padding:18px}.notice{background:#fff4d6;border:1px solid #e1c678;padding:13px;line-height:1.5;border-radius:7px}.columns{display:grid;grid-template-columns:1fr 1fr;gap:18px}.arm{min-width:0}.card,.panel{background:white;border:1px solid #ccd8e3;border-radius:8px;padding:14px;margin:12px 0}.label{font-weight:700;color:#1c567f}.table{overflow:auto;max-height:430px}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #c5d2de;padding:6px;text-align:left;vertical-align:top}th{background:#eaf1f7;position:sticky;top:0}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px ui-monospace,monospace;line-height:1.5}.context{background:#f2f6fa;padding:9px;margin:9px 0}summary{cursor:pointer;font-weight:600}details{margin-top:10px}#question{font-size:20px;line-height:1.5}#identity{font-size:13px;color:#4c6277}.badge{display:inline-block;padding:5px 9px;border-radius:5px;background:#e4edf6;font-size:13px;margin:3px}.GAIN{background:#dcf4e6}.LOSS{background:#ffe0de}.oracle{border-left:4px solid #bf8d36}.rankline{font-size:13px;line-height:1.6}.pool{max-height:440px;overflow:auto}.count{font-size:12px;color:#566f85}@media(max-width:900px){.columns{grid-template-columns:1fr}.toolbar{flex-wrap:wrap}}
</style><header><h1>FinAgent · query → hai Top5 → nguồn và proof rerank</h1><small>OFFLINE RESEARCH WORKBENCH · fixed Dense20 ∪ BM2520 · 150 QA đã khóa · không tạo đáp án</small></header>
<div class="toolbar"><select id="dataset" aria-label="Bộ dữ liệu"></select><select id="change" aria-label="Thay đổi canonical"><option value="">Mọi thay đổi</option><option>GAIN</option><option>LOSS</option><option>UNCHANGED</option></select><input id="filter" placeholder="Tìm ID hoặc câu hỏi" aria-label="Tìm câu hỏi"><select id="qa" aria-label="Câu hỏi"></select><button id="previous" aria-label="Câu trước">←</button><button id="next" aria-label="Câu sau">→</button><span id="count" class="count"></span></div>
<main><p class="notice">Witness rerank chỉ đổi thứ tự trong pool control đã khóa; Top5 vẫn là 5 C1 chunks canonical. Context cùng trang trong hai panel là nguồn cho reviewer kiểm scope/đơn vị/kỳ, không chứng minh mọi metadata thuộc bảng và không phải citation do model tạo. Nhãn Gold/oracle bên dưới chỉ dùng đánh giá sau joint lock; không phải input rerank. Canonical coverage không phải semantic accuracy; HPG human review còn pending.</p>
<details class="panel"><summary>Metrics và khóa</summary><pre id="metrics"></pre></details><h2 id="question"></h2><p id="identity"></p><div id="badges"></div>
<details class="panel oracle"><summary>Gold/pool ceiling · evaluation-only</summary><pre id="oracle"></pre></details>
<details class="panel"><summary>Toàn bộ pool · rank cũ → rank mới và source proof</summary><div class="pool"><table><thead><tr><th>Pool rank</th><th>Rerank rank</th><th>Chunk</th><th>RRF gốc</th><th>Delta nguồn</th><th>Điểm rerank</th><th>Period / scope</th></tr></thead><tbody id="pool"></tbody></table></div><label>Proof của chunk <select id="proofSelect"></select></label><pre id="poolProof"></pre></details>
<div class="columns"><section class="arm"><h2>Control · RRF Top5 gốc</h2><div id="control"></div></section><section class="arm"><h2>Candidate · witness rerank trong pool</h2><div id="witness_rerank"></div></section></div></main>
<script type="application/json" id="payload">__PAYLOAD__</script><script>
'use strict';const DATA=JSON.parse(document.getElementById('payload').textContent),$=id=>document.getElementById(id);let current=[],active=null;
const labels={TOP5_GOLD_COMPLETE:'Top5 đủ Gold canonical',POTENTIALLY_RESCUABLE_BY_RERANK_WITHIN5:'Pool có tập ≤5 cover đủ Gold',POOL_GOLD_COMPLETE_BUT_REQUIRES_MORE_THAN5:'Union đủ Gold, cần >5 chunks',CANONICAL_GOLD_MISSING_FROM_POOL:'Pool thiếu Gold canonical'};
function node(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;}
function opts(select,rows){select.replaceChildren();for(const [value,text]of rows){const o=node('option',text);o.value=value;select.append(o);}}
function json(value){return JSON.stringify(value,null,2);}function number(x){return typeof x==='number'?x.toFixed(6):'—';}
opts($('dataset'),[...new Set(DATA.rows.map(r=>r.dataset))].map(d=>[d,d]));$('metrics').textContent=json({metrics:DATA.metrics,locks:DATA.locks,labels:'CANONICAL_ONLY_NOT_ANSWER_ACCURACY'});
function list(){const needle=$('filter').value.toLocaleLowerCase('vi'),change=$('change').value;current=DATA.rows.filter(r=>r.dataset===$('dataset').value&&(!change||r.change===change)&&(r.qa_id+' '+r.question).toLocaleLowerCase('vi').includes(needle));opts($('qa'),current.map((r,i)=>[String(i),r.qa_id+' · '+r.change]));$('count').textContent=current.length+' / 50 câu';show();}
function show(){active=current[Number($('qa').value)]||null;for(const arm of ['control','witness_rerank'])$(arm).replaceChildren();$('pool').replaceChildren();$('badges').replaceChildren();opts($('proofSelect'),[]);$('poolProof').textContent='';$('oracle').textContent='';$('question').textContent=active?active.question:'Không có câu phù hợp';$('identity').textContent=active?active.qa_id+' · '+active.dataset+' · '+active.source_document_id:'';if(!active)return;const r=active,o=r.oracle_evaluation_only;
$('badges').append(node('span',r.change+' · canonical complete@5','badge '+r.change),node('span',labels[o.classification]||o.classification,'badge'));$('oracle').textContent=json(o);
for(const proof of r.full_pool_trace){const tr=node('tr');for(const text of [proof.original_rank,proof.reranked_rank,proof.chunk_id,number(proof.frozen_rrf_score),number(proof.source_score_delta),number(proof.rerank_score),proof.period_relation+' / '+proof.scope_relation])tr.append(node('td',String(text)));$('pool').append(tr);}opts($('proofSelect'),r.full_pool_trace.map(p=>[p.chunk_id,p.chunk_id+' · '+p.original_rank+' → '+p.reranked_rank]));proof();
for(const arm of ['control','witness_rerank'])for(const hit of r[arm]){const p=hit.rerank_proof,c=node('article',undefined,'card');c.append(node('div','#'+hit.rank+' · '+hit.chunk_id+' · Trang '+hit.page,'label'),node('div','Pool rank '+p.original_rank+' → rerank rank '+p.reranked_rank+' | RRF gốc '+number(hit.score)+' | Δ nguồn '+number(p.source_score_delta)+' | rerank '+number(p.rerank_score),'rankline'));const view=node('div',undefined,'table');view.innerHTML=hit.safe_source_html;c.append(view);const raw=node('details');raw.append(node('summary','Nguyên canonical C1'),node('pre',hit.content));c.append(raw);const why=node('details');why.append(node('summary','Source witness và các thành phần điểm'),node('pre',json(p)));c.append(why);const ctx=node('details');ctx.append(node('summary','Nguồn cùng trang để review · '+hit.context.length+' records'));for(const s of hit.context){const block=node('div',undefined,'context');block.append(node('b',s.source_unit_id+' · Trang '+s.page),node('pre',s.quote));ctx.append(block);}c.append(ctx);$(arm).append(c);}}
function proof(){if(active){const p=active.full_pool_trace.find(p=>p.chunk_id===$('proofSelect').value);$('poolProof').textContent=p?json(p):'';}}
for(const id of ['dataset','change'])$(id).addEventListener('change',list);$('filter').addEventListener('input',list);$('qa').addEventListener('change',show);$('proofSelect').addEventListener('change',proof);for(const [id,delta]of [['previous',-1],['next',1]])$(id).addEventListener('click',()=>{if(current.length){$('qa').value=String((Number($('qa').value)+delta+current.length)%current.length);show();}});list();
</script></html>'''


def encode_payload(payload):
    return json.dumps(payload, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')


def build(run, audit, output):
    run, audit, output = local(run), local(audit), local(output)
    require(not output.exists() and output.parent == OWN / 'runs'
            and output.name.startswith('pool_rerank_workbench_'), 'new append-only workbench output required')
    locks = verify_inputs(run, audit)
    prepared = read(run / 'prepared.json')
    predictions = {dataset: {arm: read(run / 'predictions' / dataset / arm / 'raw_top5.jsonl', True)
                            for arm in ARMS} for dataset in DATASETS}
    traces = {dataset: read(run / 'predictions' / dataset / 'witness_rerank/full_pool_trace.jsonl', True)
              for dataset in DATASETS}
    rows = make_rows(prepared, predictions, traces, read(audit / 'per_question.jsonl', True),
                     read(run / 'evaluation/paired_changes.jsonl', True))
    summary = read(run / 'evaluation/summary.json')
    encoded = encode_payload({'rows': rows, 'metrics': summary, 'locks': locks,
                             'oracle_labels_evaluation_only_not_reranker_inputs': True})
    output.mkdir()
    with (output / 'index.html').open('x', encoding='utf8', newline='\n') as stream:
        stream.write(PAGE.replace('__PAYLOAD__', encoded))
    write(output / 'manifest.json', {'status': 'OFFLINE_LOCKED_FIXED_POOL_RERANK_REVIEW_NOT_PRODUCTION',
        'qa_count': len(rows), 'arm_records': len(rows) * 2, **locks,
        'workbench_script_sha256': sha(__file__), 'html_sha256': sha(output / 'index.html'),
        'Gold_content_reads': 0, 'new_model_calls': 0, 'new_API_calls': 0, 'FPT_opened': False,
        'oracle_labels_evaluation_only_not_reranker_inputs': True, 'fixed_pool_membership_preserved': True,
        'untrusted_source_html_sanitized': True, 'source_context_is_reviewer_evidence': True,
        'service_promoted': False})
    return {'qa_count': len(rows), 'workbench': str(output / 'index.html'),
            'manifest_sha256': sha(output / 'manifest.json')}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--audit', default=str(OWN / 'runs/pool_ceiling_audit_20261027_a'))
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.run, args.audit, args.output), ensure_ascii=True))
