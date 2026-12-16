"""Readable locked app outcomes; no inference or benchmark answer inputs."""
import hashlib,html,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];RUN=ROOT/'runs/v10_quality_revision_20261103_a'
def read(p):return json.loads(p.read_text(encoding='utf8'))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def esc(x):return html.escape(str(x or ''),quote=True)
def main():
    lock=read(RUN/'manual_predictions_lock.json')
    assert sha(RUN/'manual_outcomes.jsonl')==lock['outcomes_sha256']
    assert sha(RUN/'manual_http_trace.jsonl')==lock['http_trace_sha256']
    cases={r['id']:r for r in [json.loads(s) for p in (ROOT/'runs/dialogue_repair_20261103_a/manual_cases.jsonl',RUN/'new_variants.jsonl') for s in p.read_text(encoding='utf8').splitlines()]}
    records=[json.loads(s) for s in (RUN/'manual_outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    cards=[];packs={}
    for row in records:
        parts=[];review_turns=[]
        for turn in row['turns']:
            steps=[];parts.append('<h3>Lượt '+esc(turn['turn'])+'</h3><p><b>'+esc(turn['question'])+'</b></p>')
            for name in ('initial','resolution'):
                stage=turn.get(name)
                if not stage:continue
                d=stage['payload'];steps.append({'stage':name,'http_status':stage['http_status'],'decision':d})
                parts.append('<p>'+esc(name)+' · HTTP '+esc(stage['http_status'])+' · '+esc(d.get('action'))+'</p><p>'+esc(d.get('prompt') or d.get('message'))+'</p>')
                if d.get('options'):parts.append('<ul>'+''.join('<li>'+esc(x['label'])+'</li>' for x in d['options'])+'</ul>')
                if stage.get('body',{}).get('free_text'):parts.append('<p><b>Làm rõ đã soạn trước:</b> '+esc(stage['body']['free_text'])+'</p>')
                if d.get('resolved_question'):parts.append('<p><b>Query:</b> '+esc(d['resolved_question'])+'</p>')
                if d.get('confirmed_slots'):parts.append('<details><summary>Đã xác nhận</summary><pre>'+esc(json.dumps(d['confirmed_slots'],ensure_ascii=False,indent=2))+'</pre></details>')
            answer=turn.get('answer') or {};payload=answer.get('payload') or {};result=payload.get('result') or {}
            citation_sources=[]
            parts.append('<p><b>Đáp án:</b> '+esc(result.get('answer_text') or turn.get('status') or payload.get('detail'))+'</p>')
            for citation in result.get('citations',[]):
                source=(result.get('source_catalog') or {}).get(citation['source_id'])
                citation_sources.append({'citation':citation,'source_catalog_entry':source})
                parts.append('<blockquote>'+esc(citation.get('quote'))+'<br><small>'+esc(citation['source_id'])+' · PDF '+esc(citation.get('pdf_page',citation.get('page')))+'</small></blockquote>')
            for hit in result.get('top5',[]):
                parts.append('<details><summary>'+esc(hit.get('chunk_id'))+' · PDF '+esc(hit.get('page'))+'</summary><pre>'+esc(hit.get('content',hit.get('text','')))+'</pre></details>')
            review_turns.append({'turn':turn['turn'],'question':turn['question'],'stages':steps,
                'status':turn.get('status'),'final_action':turn.get('final_action'),
                'answer_http_status':answer.get('http_status'),'answer_seconds':answer.get('seconds'),
                'answer_text':result.get('answer_text'),'answer_status':result.get('status'),
                'citation_validation':result.get('citation_validation'),'citation_sources':citation_sources,
                'top5':result.get('top5',[]),'source_context_states':result.get('source_context_states'),
                'context':result.get('context'),'claims':result.get('claims'),
                'source_scope_validation':result.get('source_scope_findings'),
                'operational_detail':payload.get('detail')})
        packs.setdefault(row['document_id'],[]).append({'case_id':row['case_id'],'type':row['type'],
            'expected_behavior':cases[row['case_id']]['expected_behavior'],'turns':review_turns})
        cards.append('<article data-doc="'+esc(row['document_id'])+'"><h2>'+esc(row['case_id'])+' · '+esc(row['document_id'])+'</h2>'+''.join(parts)+'</article>')
    for doc,pack in packs.items():
        with (RUN/('review_input_'+doc+'.json')).open('x',encoding='utf8') as f:json.dump(pack,f,ensure_ascii=False,indent=2);f.write('\n')
    page='''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>43 lượt kiểm ứng dụng</title><style>body{font:16px/1.6 system-ui;background:#eef3f8;color:#15304e;max-width:1100px;margin:auto;padding:24px}article,header{background:white;border:1px solid #cddbe8;border-radius:12px;padding:20px;margin:18px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;font-size:14px}blockquote{border-left:3px solid #2174bb;margin:12px 0;padding:10px;background:#f3f8fd}a{color:#155fa6}</style><header><h1>36 lượt đối chứng V10 và 7 lượt mới</h1><p>Outputs khóa trước review. Mọi lỗi, từ chối và hỏi lại giữ nguyên. Đây là kiểm pilot DEV.</p><a href="manual_predictions_lock.json">Khóa outputs</a> · <a href="review_dashboard.html">Bảng đối chứng</a> · <a href="preregistration.json">Protocol</a></header>'''+''.join(cards)+'</html>'
    with (RUN/'index.html').open('x',encoding='utf8') as f:f.write(page)
    print(json.dumps({'status':'LOCKED_REVIEW_ARTIFACTS_CREATED','cases':len(records),'documents':len(packs)}))
if __name__=='__main__':main()
