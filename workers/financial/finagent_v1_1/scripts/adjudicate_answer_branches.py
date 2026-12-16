"""Evaluation-only: packet và compiler đáp án đã khóa; không import model/API."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
RUN = OWN / 'runs/capability_r5_resume_20261021_a'
OUT = OWN / 'runs/answer_branch_adjudication_20261026_b'
ARMS = ('full_v1_live_recorded', 'witness_only')
DATASETS = ('sawaco_dev', 'acb_dev2')
VERDICTS = {'CORRECT','PARTIAL','INCORRECT','ABSTAIN','OPERATIONAL_ERROR','UNRESOLVED_REVIEW'}
SUPPORT = {'COMPLETE','PARTIAL','NONE','CONTRADICTS','NOT_APPLICABLE','UNRESOLVED'}
READS = []


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def local(path):
    s = str(path)
    if s.startswith('/mnt/d/'):
        return PROJECT.parent / s[len('/mnt/d/'):]
    p = Path(s)
    return p if p.is_absolute() else PROJECT / p


def read(path, jsonl=False):
    path = Path(path)
    READS.append({'path':str(path), 'sha256':digest(path), 'evaluation_only':True})
    value = path.read_text(encoding='utf-8-sig')
    return [json.loads(x) for x in value.splitlines() if x.strip()] if jsonl else json.loads(value)


def write(path, value, jsonl=False):
    path = Path(path)
    require(not path.exists(), 'Refuse overwrite: '+str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    text = ''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in value) if jsonl else json.dumps(value,ensure_ascii=False,indent=2)+'\n'
    path.write_text(text,encoding='utf-8')


def sid(value):
    if not isinstance(value,dict):
        return ''
    raw = value.get('source_unit_id') or value.get('cell_id') or value.get('fact_id') or value.get('block_id') or ''
    return raw.split(':')[-1]


def compact_answer(row):
    keys = ('status','answer_text','reasons','answer_kind','answer_components','calculation',
            'query_spec','bindings','citations','selected_plan_citations','unknown_used_evidence_labels')
    out = {k:row[k] for k in keys if k in row}
    for key in ('citations','selected_plan_citations'):
        out[key] = [{k:v for k,v in c.items() if k not in ('grounding','context_source_ids')} for c in row.get(key,[])]
    if 'baseline_plan' in row:
        out['actual_baseline_plan'] = row['baseline_plan']
        out['generation'] = row.get('baseline_generation')
    return out


def source_view(source_id, registry):
    r = registry.get(source_id)
    if not r:
        return {'source_unit_id':source_id,'missing':True}
    view = {k:r.get(k) for k in ('source_unit_id','source_document_id','page','block_id','table','text')}
    t = r.get('table')
    if t and isinstance(t.get('row'),int) and isinstance(t.get('col'),int):
        table_id, row, col = t.get('table_id'), t.get('row'), t.get('col')
        cells = [x for x in registry.values() if (x.get('table') or {}).get('table_id') == table_id
                 and isinstance(x['table'].get('row'),int) and isinstance(x['table'].get('col'),int)]
        neighbors = [x for x in cells if (x['table'].get('row') == row or
            (x['table'].get('row',999) < row and (x['table'].get('row',999) <= 2 or x['table'].get('col',999) < col)))]
        view['row_header_outline_source'] = [{'source_unit_id':x['source_unit_id'],
            'row':x['table']['row'],'col':x['table']['col'],'text':x.get('text','')}
            for x in neighbors if x.get('text')]
    view['page_text_source'] = [{'source_unit_id':x['source_unit_id'],'text':x.get('text','')}
        for x in registry.values() if not x.get('table') and x.get('page')==r.get('page') and x.get('text')]
    return view


def prepare():
    require(not OUT.exists(), 'Attempt already exists')
    lock = read(RUN/'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('gold_reads_before_lock') == 0,'Invalid old lock')
    require(digest(RUN/'preregistration.json') == lock['preregistration_sha256'],'Prereg drift')
    prereg = read(RUN/'preregistration.json')
    require(digest(RUN/'access_log.json')==lock['access_log_sha256'],'Access drift')
    protocol=OWN/'docs/answer_branch_adjudication_protocol_20261026.md'
    pins = [{'path':str(RUN/'prediction_lock.json'),'sha256':digest(RUN/'prediction_lock.json')},
            {'path':str(protocol),'sha256':digest(protocol)}, {'path':str(Path(__file__)),'sha256':digest(__file__)}]
    predictions = {}
    for d in DATASETS:
        for arm in ARMS:
            entry = next(x for x in lock['predictions'] if x['dataset']==d and x['arm']==arm)
            path=local(entry['path'])
            require(path == RUN/d/(arm+'.jsonl') and digest(path)==entry['sha256'],'Prediction drift')
            predictions[d,arm]=read(path,True)
            require(len(predictions[d,arm])==50,'Prediction count')
            pins.append({'path':str(path),'sha256':entry['sha256']})
    packets=[]
    for d in DATASETS:
        config=prereg['dataset_configs'][d]
        regpath=local(config['registry_path'])
        require(digest(regpath)==config['registry_sha256'],'Source registry drift')
        registry={r['source_unit_id']:r for r in read(regpath,True)}
        require({r['source_document_id'] for r in registry.values()}=={config['source_document_id']},'Document identity drift')
        pins.append({'path':str(regpath),'sha256':config['registry_sha256']})
        goldpath=local(config['gold_path'])
        require(digest(goldpath)==config['gold_sha256'],'Gold drift')
        gold=read(goldpath,True)
        pins.append({'path':str(goldpath),'sha256':config['gold_sha256']})
        require(len(gold)==50 and len({g['id'] for g in gold})==50,'Gold count')
        write(OUT/'sources'/(d+'_registry.jsonl'),list(registry.values()),True)
        for i,g in enumerate(gold):
            answers={a:predictions[d,a][i] for a in ARMS}
            require(all(r['qa_id']==g['id'] and r['question']==g['question'] for r in answers.values()),'Question/order drift')
            evidence=[*g.get('evidence',[]),*g.get('source_context',[])]
            for r in answers.values():
                evidence += r.get('citations',[]) + r.get('selected_plan_citations',[])
            source_ids=sorted({sid(e) for e in evidence if sid(e)})
            packet={'dataset':d,'qa_id':g['id'],'question':g['question'],
                    'gold':g,'answers':{a:compact_answer(r) for a,r in answers.items()},
                    'source_views':[source_view(s,registry) for s in source_ids]}
            packets.append(packet)
            write(OUT/'packets'/d/(g['id']+'.json'),packet)
    write(OUT/'packets.jsonl',packets,True)
    write(OUT/'input_manifest.json',{'status':'PACKETS_READY_POST_LOCK_EVALUATION_ONLY',
        'timestamp_utc':datetime.now(timezone.utc).isoformat(),'qa_count':100,'arms':list(ARMS),
        'annotation_authority':'AI_ASSISTED_PROVISIONAL_NOT_HUMAN_ACCEPTANCE',
        'prior_dev_gold_exposure':True,'gemini_calls':0,'new_inference_executed':False,
        'fpt_content_reads':0,'pins':pins,'packets_sha256':digest(OUT/'packets.jsonl')})
    write(OUT/'packet_access_log.json',{'reads':READS,'gold_reads_stage':'POST_PREDICTION_LOCK_EVALUATION',
        'gemini_calls':0,'new_model_calls':0,'fpt_content_reads':0})
    print('PACKETS_READY qa_count=100 answers=200')


def validate_refs(refs, registry):
    require(isinstance(refs,list),'Source refs list')
    for ref in refs:
        row=registry.get(ref['source_unit_id'])
        require(row and ref.get('quote') and ref['quote'] in row.get('text',''),'Invalid source quote')


def validate_annotations(packets, annotations, registries):
    expected={(p['dataset'],p['qa_id'],a) for p in packets for a in p['answers']}
    actual=[(r['dataset'],r['qa_id'],r['arm']) for r in annotations]
    require(len(actual)==len(set(actual)) and set(actual)==expected,'Incomplete/duplicate annotation matrix')
    for r in annotations:
        require(r['verdict'] in VERDICTS and r['citation_support'] in SUPPORT,'Invalid verdict')
        require(r.get('rationale') and r.get('error_stage') and r.get('human_verdict') is None,'Annotation rationale/human authority')
        validate_refs(r.get('source_refs',[]),registries[r['dataset']])
        if r['verdict'] in {'CORRECT','INCORRECT','PARTIAL'}:
            require(r.get('source_refs'),'Content verdict needs source proof')


def summarize(annotations):
    result=[]
    for d,a in sorted({(r['dataset'],r['arm']) for r in annotations}):
        rows=[r for r in annotations if r['dataset']==d and r['arm']==a]
        counts=Counter(r['verdict'] for r in rows)
        result.append({'dataset':d,'arm':a,'qa_count':len(rows),'verdict_counts':dict(counts),
            'correct_content':counts['CORRECT'],
            'correct_with_complete_citation':sum(r['verdict']=='CORRECT' and r['citation_support']=='COMPLETE' for r in rows),
            'incorrect_assertions':counts['INCORRECT'],'operational_errors':counts['OPERATIONAL_ERROR'],
            'abstentions':counts['ABSTAIN'],'partial':counts['PARTIAL'],'unresolved':counts['UNRESOLVED_REVIEW'],
            'answered_content_count':sum(counts[k] for k in ('CORRECT','PARTIAL','INCORRECT'))})
    return result


def render_html(packets, annotations):
    lookup={(r['dataset'],r['qa_id'],r['arm']):r for r in annotations}
    out=['<!doctype html><html lang="vi"><meta charset="utf-8"><title>Đối chiếu đáp án</title>',
         '<style>body{font:16px system-ui;margin:28px;color:#18212d}article{border-top:2px solid #b9c9d8;padding:18px 0}pre{white-space:pre-wrap;background:#f2f5f8;padding:14px}.arms{display:grid;grid-template-columns:1fr 1fr;gap:20px}details{margin:12px 0}small{color:#47596b}</style>',
         '<h1>100 câu: đáp án thực tế → verdict → nguồn</h1><p>Review AI hỗ trợ, chưa có human acceptance. Không generation mới.</p>']
    for p in packets:
        out.append('<article><h2>'+escape(p['qa_id'])+'</h2><p>'+escape(p['question'])+'</p><div class="arms">')
        for arm,answer in p['answers'].items():
            r=lookup.get((p['dataset'],p['qa_id'],arm),{})
            out.append('<section><h3>'+escape(arm)+'</h3><pre>'+escape(answer.get('answer_text') or '[Không có answer_text]')+'</pre><b>'+escape(r.get('verdict','PENDING'))+' / '+escape(r.get('citation_support',''))+'</b><p>'+escape(r.get('rationale',''))+'</p><small>'+escape(json.dumps(r.get('source_refs',[]),ensure_ascii=False))+'</small></section>')
        out.append('</div><details><summary>Gold và canonical source views dùng để chấm</summary><pre>'+escape(json.dumps({'gold':p.get('gold'),'sources':p.get('source_views')},ensure_ascii=False,indent=2))+'</pre></details></article>')
    return ''.join(out)+'</html>'


def compile_review():
    manifest=read(OUT/'input_manifest.json')
    for pin in manifest['pins']:
        require(digest(local(pin['path']))==pin['sha256'],'Input drift after review')
    require(digest(OUT/'packets.jsonl')==manifest['packets_sha256'],'Packet drift')
    packets=read(OUT/'packets.jsonl',True)
    annotations=[]
    for p in sorted((OUT/'annotations').glob('*.jsonl')):
        annotations += read(p,True)
    regs={d:{r['source_unit_id']:r for r in read(OUT/'sources'/(d+'_registry.jsonl'),True)} for d in DATASETS}
    validate_annotations(packets,annotations,regs)
    index={(r['dataset'],r['qa_id'],r['arm']):r for r in annotations}
    annotations=[index[p['dataset'],p['qa_id'],a] for p in packets for a in ARMS]
    write(OUT/'compiled/annotations.jsonl',annotations,True)
    summary={'status':'AI_ASSISTED_ANSWER_REVIEW_COMPLETE_HUMAN_PENDING','qa_count':100,'outcomes':200,
             'new_api_calls':0,'human_review_accepted':False,'production_release_approved':False,
             'reports':summarize(annotations)}
    write(OUT/'compiled/summary.json',summary)
    html=OUT/'compiled/query_answer_verdict.html'
    require(not html.exists(),'Refuse overwrite')
    html.write_text(render_html(packets,annotations),encoding='utf-8')
    write(OUT/'compiled/access_log.json',{'reads':READS,'gold_reads_stage':'POST_LOCK_EVALUATION',
          'api_calls':0,'model_generation_calls':0,'fpt_content_reads':0})
    files=[p for p in OUT.rglob('*') if p.is_file() and p.name!='review_lock.json']
    write(OUT/'review_lock.json',{'status':summary['status'],'timestamp_utc':datetime.now(timezone.utc).isoformat(),
        'pins':[{'path':str(p.relative_to(OUT)),'sha256':digest(p),'size_bytes':p.stat().st_size} for p in sorted(files)]})
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['prepare','compile'])
    args=parser.parse_args()
    prepare() if args.mode=='prepare' else compile_review()
