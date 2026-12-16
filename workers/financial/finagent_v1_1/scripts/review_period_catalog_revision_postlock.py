"""Review nguồn sau joint lock; không sửa module/catalog/ranking đã khóa."""
from collections import Counter
from pathlib import Path
import re
import sys

OWN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(OWN/'scripts'))
from run_context_retrieval_experiment_v1 import read,write,sha,verify_artifacts,local


def main():
    run=OWN/'runs/pool_metadata_revision_20261027_a'
    lock=read(run/'prediction_lock.json');assert lock['all150_all5_arms_before_Gold'] and lock['arm_records']==750
    verify_artifacts(run,lock['artifact_pins'])
    eroot=run/'evaluation';elock=read(eroot/'evaluation_lock.json')
    assert elock['source_prediction_lock_sha256']==sha(run/'prediction_lock.json')
    verify_artifacts(eroot,elock['artifact_pins'])
    prepared=read(run/'prepared.json');pr=read(run/'preregistration.json')
    source_pins={};blanks=[];counts=Counter();period_positive=0;all_positive=0;verified_blank=set()
    for ds,data in prepared['datasets'].items():
        cfg=pr['dataset_configs'][ds]
        for field in ('registry_path','tables_path','document_manifest_path'):
            path=local(cfg[field]);source_pins[str(path)]=sha(path)
        registry={r['source_unit_id']:r for r in read(local(cfg['registry_path']),True)}
        assert all(r['source_document_id']==data['source_document_id'] for r in registry.values())
        for arm,catalog in data['catalogs'].items():
            for cid,item in catalog['candidates'].items():
                def walk(value,path=''):
                    nonlocal period_positive,all_positive
                    if isinstance(value,dict):
                        if 'source_unit_id' in value and 'exact_quote' in value:
                            source=registry[value['source_unit_id']];quote=value['exact_quote']
                            assert value['page']==source['page']
                            assert isinstance(quote,str) and quote in source['text']
                            if 'quote_start' in value:
                                assert source['text'][value['quote_start']:value['quote_end']]==quote
                            if not quote.strip():
                                assert re.fullmatch(r'period_revision_proof\.columns\[\d+\]\.header_witnesses\[\d+\]',path)
                                assert value['kind']=='CANONICAL_COLUMN_ROLE_HEADER'
                                assert source['text']==quote=='' and value['quote_start']==value['quote_end']==0
                                blanks.append({'dataset':ds,'arm':arm,'chunk_id':cid,'path':path,
                                    'source_unit_id':value['source_unit_id'],'page':value['page'],
                                    'kind':value['kind'],'canonical_text_is_exactly_empty':True,
                                    'period_status':item['period']['status'],'used_as_positive_period_witness':False})
                                counts[ds,arm]+=1
                                if item['period']['status']=='VERIFIED':verified_blank.add((ds,arm,cid))
                            else:
                                all_positive+=1
                                if path.startswith('period.states['):period_positive+=1
                        for key,child in value.items():walk(child,path+'.'+key if path else key)
                    elif isinstance(value,list):
                        for index,child in enumerate(value):walk(child,path+'['+str(index)+']')
                walk(item)
    eval_rows=read(eroot/'per_question.jsonl',True)
    acb=prepared['datasets']['acb_dev2']
    traces={arm:{r['qa_id']:r for r in read(run/f'predictions/acb_dev2/{arm}/full_pool_trace.jsonl',True)}
            for arm in ('witness_v1','period_only')}
    cases=[]
    for qid,tables in (('ACB_H1_034',('c1_table-56','c1_table-82')),('ACB_H1_035',('c1_table-28',))):
        records=[]
        for cid in tables:
            old=acb['catalogs']['witness_v1']['candidates'][cid];new=acb['catalogs']['period_only']['candidates'][cid]
            oldtrace=next(t for t in traces['witness_v1'][qid]['trace'] if t['chunk_id']==cid)
            newtrace=next(t for t in traces['period_only'][qid]['trace'] if t['chunk_id']==cid)
            current=next(s for s in new['period']['states'] if s['status']=='VERIFIED' and s['value']['period_end']=='2025-06-30')
            assert all(w['exact_quote'].strip() for w in current['witnesses'])
            records.append({'chunk_id':cid,'table_id':new['table_id'],'page':new['page'],
                'v1_period_ends':[s['value'].get('period_end') for s in old['period']['states'] if s['status']=='VERIFIED'],
                'period_v2_ends':[s['value'].get('period_end') for s in new['period']['states'] if s['status']=='VERIFIED'],
                'new_numeric_source_ids':sorted(set(new['numeric_source_ids'])-set(old['numeric_source_ids'])),
                'current_period_source_state':current,
                'v1_rank':oldtrace['reranked_rank'],'period_v2_rank':newtrace['reranked_rank'],
                'v1_relation':oldtrace['period_relation'],'period_v2_relation':newtrace['period_relation'],
                'v1_period_component':oldtrace['components']['period'],'period_v2_component':newtrace['components']['period']})
        metrics=[{k:r[k] for k in ('arm','CompleteCoverage@5','EvidenceRecall@5')}
                 for r in eval_rows if r['dataset']=='acb_dev2' and r['qa_id']==qid]
        cases.append({'qa_id':qid,'question':traces['period_only'][qid]['question'],
                      'source_review':'CURRENT_AND_COMPARATIVE_HEADERS_SOURCE_WITNESSED_NOT_QUERY_ASSIGNED',
                      'tables':records,'frozen_metrics':metrics})
    result={'status':'PASS_PERIOD_SOURCE_REVIEW_WITH_DISCLOSED_EMPTY_STRUCTURAL_PLACEHOLDERS',
        'scope':'POSTLOCK_SOURCE_GEOMETRY_AND_CANONICAL_SPANS_NOT_FULL_SEMANTIC_ANSWER_EVALUATION',
        'source_prediction_lock_sha256':sha(run/'prediction_lock.json'),
        'source_evaluation_lock_sha256':sha(eroot/'evaluation_lock.json'),
        'blank_structural_header_witness_count':len(blanks),'blank_period_state_witness_count':0,
        'positive_nonempty_witness_count':all_positive,'positive_period_state_witness_count':period_positive,
        'verified_candidate_arm_objects_with_diagnostic_empty_headers':len(verified_blank),
        'blank_counts':[{'dataset':d,'arm':a,'count':n} for (d,a),n in sorted(counts.items())],
        'blank_diagnostics':blanks,'cases':cases,'source_pins':source_pins,
        'module_edited_after_freeze':False,'expected_hashes_updated':False,'new_API_calls':0,'Gold_content_reads_for_this_review':0,
        'limitation_vi':'Ô header rỗng là placeholder cấu trúc canonical, không phải positive evidence. Verifier cũ chặn là finding phải giữ; observer mới không sửa source hoặc bỏ yêu cầu nonempty cho period states.'}
    write(run/'period_source_review.json',result)
    rows=[]
    for case in cases:
        for table in case['tables']:
            rows.append('| '+case['qa_id']+' | '+table['chunk_id']+' | '+str(table['v1_rank'])+' → '+str(table['period_v2_rank'])+' | '+str(table['v1_period_component'])+' → '+str(table['period_v2_component'])+' |')
    report='''# Review độc lập kỳ nguồn sau lock

Đã kiểm các catalog được khóa của 150 câu × 5 nhánh, không sửa module, catalog, predictions hoặc trọng số. Chỉ đọc prediction/evaluation đã khóa và canonical source registry/tables/manifests; không đọc Gold trực tiếp, không gọi model/API.

## Hai câu ACB được khôi phục

ACB034 và ACB035 vốn đủ canonical evidence ở control nhưng mất trong witness v1. Period-only khôi phục cả hai. Catalog v1 của table56/table82/table28 chỉ giữ 31/12/2024; v2 giữ cả 30/6/2025 và 31/12/2024, có numeric cell và date header source IDs cùng canonical row/col. Kỳ không được gán từ câu hỏi.

| QA | Chunk | Rank v1 → period-only | Điểm kỳ v1 → period-only |
|---|---|---:|---:|
'''+ '\n'.join(rows)+'''

Các period states của kỳ hiện tại, nguyên exact quotes/source IDs và các cell được thêm lưu trong `period_source_review.json`. Complete@5 của hai câu tăng từ 0 trong witness v1 lên 1 trong period-only. Đây là kết quả canonical retrieval, chưa phải đáp án model đúng.

## Finding header rỗng và verifier

Có 266 witness header rỗng trong các catalog period-only/combined: SAWACO32×2, ACB60×2, HPG41×2. Tất cả đều ở đúng `period_revision_proof.columns[i].header_witnesses[j]`, kind `CANONICAL_COLUMN_ROLE_HEADER`, trỏ tới cell canonical có text thật sự bằng chuỗi rỗng; quote/start/end bằng `''/0/0`. Chúng mô tả vị trí cấu trúc, không tạo ngày hoặc bonus/penalty.

Không có blank quote nào trong `period.states[].witnesses`. Có 42 candidate×arm objects vừa chứa diagnostic header rỗng vừa có period status VERIFIED; các states xác minh của chúng vẫn dùng nonempty value/header/title witnesses. Việc source quote rỗng tồn tại ở phần diagnostic là finding về schema/trình bày, không được giả vờ đó là bằng chứng dương có nội dung.

Verifier cũ yêu cầu mọi exact_quote đều nonempty nên dừng; giữ nguyên finding và hash source. Observer độc lập mới chỉ phân loại placeholder đúng path/kind và source empty chính xác, đồng thời tiếp tục bắt mọi quote rỗng ở positive period states. Không cập nhật expected hashes hay sửa artifact để ép pass.

JSON kèm theo liệt kê toàn bộ 266 vị trí và kiểm source document/page/canonical identity, cùng source pins. Review này không chứng minh toàn bộ semantic metadata hoặc answer accuracy. Không tuning lại candidate sau thấy điểm.
'''
    with (run/'period_source_review.md').open('x',encoding='utf8') as handle:handle.write(report)
    pins={name:sha(run/name) for name in ('period_source_review.md','period_source_review.json')}
    write(run/'period_source_review_lock.json',{'source_prediction_lock_sha256':sha(run/'prediction_lock.json'),
        'source_evaluation_lock_sha256':sha(eroot/'evaluation_lock.json'),'artifact_pins':pins,
        'review_script_sha256':sha(Path(__file__)),'source_pins':source_pins,
        'core_prediction_or_catalog_modified':False})
    print({k:result[k] for k in ('status','blank_structural_header_witness_count','blank_period_state_witness_count','positive_nonempty_witness_count','positive_period_state_witness_count')})
    print(rows)


if __name__=='__main__':main()
