"""Erratum HPG target trước retrieval: period từng input, operation, narrative completeness.

Không đọc predictions/candidates; không sửa source hoặc targetv1 đã khóa.
"""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, localcontext, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path

OWN=Path(__file__).resolve().parents[1]
V1=OWN/'datasets/dev/hpg_gold_v1_20261027'
OUT=OWN/'datasets/dev/hpg_gold_v2_20261027'


def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load(p,jsonl=False):
    t=Path(p).read_text(encoding='utf8')
    return [json.loads(x) for x in t.splitlines() if x.strip()] if jsonl else json.loads(t)
def write(name,value,jsonl=False):
    with (OUT/name).open('x',encoding='utf8',newline='\n') as f:
        if jsonl:
            for r in value:f.write(json.dumps(r,ensure_ascii=False)+'\n')
        else:json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')


def main():
    v1lock=load(V1/'research_target_lock.json')
    assert sha(V1/'research_target_lock.json')=='5cd2e65a9466c025f8ccf9b543dc927ec44d3869519dccd35aafec6e304068be'
    for rel,h in v1lock['artifact_pins'].items():assert sha(V1/rel)==h,rel
    qa=load(V1/'qa_gold_hpg_draft.jsonl',True)
    before=json.loads(json.dumps(qa))
    P='2025-06-30';P0='2024-12-31';H='2025-01-01/2025-06-30';H0='2024-01-01/2024-06-30'
    periods={16:[P,P0],20:[H,H0],23:[H,H0],24:[P,P0],26:[H,H0],35:[P,P,H]}
    for n,ps in periods.items():
        r=qa[n-1]
        for e,p in zip(r['evidence'],ps):e['period']=p
        for e,p in zip(r['answer_components'],ps):e['period']=p
        if r['calculation']:
            for e,p in zip(r['calculation']['input_evidence'].values(),ps):e['period']=p
    r=qa[28];c=r['calculation']
    assert c['operation']=='share_percentage'
    c['operation']='ratio_percentage';c['formula']='numerator / denominator * 100'
    c['inputs']={'numerator':c['inputs']['part'],'denominator':c['inputs']['total']}
    c['input_evidence']={'numerator':c['input_evidence']['part'],'denominator':c['input_evidence']['total']}
    for comp,label in zip(r['answer_components'],['numerator','denominator']):comp['label']=label
    qa[41]['gold_answer']+=' Đối với khoản vay riêng phục vụ xây dựng tài sản cố định hoặc bất động sản đầu tư, lãi vay được vốn hóa kể cả khi thời gian xây dựng dưới 12 tháng.'
    # Bộ recompute độc lập kiểm source inputs chứ không chỉ sao result đã có.
    source_pins=v1lock['source_pins']
    for p,h in source_pins.items():assert sha(p)==h,p
    registry_path=next(Path(p) for p in source_pins if p.endswith('source_registry.jsonl'))
    registry={r['source_unit_id']:r for r in load(registry_path,True)}
    import importlib.util
    spec=importlib.util.spec_from_file_location('hpg_author_source',OWN/'scripts/author_hpg_gold_v1.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    trace_count=0
    for r in qa:
        for e in r['evidence']+r['source_context']:
            z=registry[e['source_unit_id']];t=z.get('table') or {}
            assert e['quote'] in z['text'] and e['page']==z['page'] and e['block_id']==z['block_id']
            assert all(e[k]==t.get(k) for k in ['table_id','row','col']) and e['cell_id']==z.get('cell_id')
        if r['calculation']:
            c=r['calculation'];v=module.recompute(c['operation'],c['inputs'])
            if c['round_decimal_places'] is not None:v=v.quantize(Decimal(1).scaleb(-c['round_decimal_places']),rounding=ROUND_HALF_UP)
            assert str(v)==r['gold_answer']==c['result']
            for e in c['input_evidence'].values():assert module.number(registry[e['source_unit_id']]['text'])==Decimal(e['value'])
            trace_count+=1
    assert trace_count==7
    assert len(qa)==len({r['id'] for r in qa})==50 and Counter(r['category'] for r in qa)==module.COUNTS
    assert all(a['question']==b['question'] and a['id']==b['id'] and a['category']==b['category']
               and [e['source_unit_id'] for e in a['evidence']]==[e['source_unit_id'] for e in b['evidence']]
               for a,b in zip(before,qa))
    assert all(r['calculation']['input_evidence']['current']['period']!=r['calculation']['input_evidence']['previous']['period']
        for r in qa if r['id'] in ['HPG_H1_024','HPG_H1_026'])
    OUT.mkdir(exist_ok=False)
    write('qa_gold_hpg_draft.jsonl',qa,True)
    write('questions_inference.jsonl',[{'qa_id':r['id'],'question':r['question']} for r in qa],True)
    assert sha(OUT/'questions_inference.jsonl')==v1lock['questions_inference_sha256']
    changes=[{'id':a['id'],'changed_fields':[k for k in a if a[k]!=b[k]],
              'basis':'SOURCE_ONLY_PRE_PREDICTION_ERRATUM'} for a,b in zip(before,qa) if a!=b]
    write('pre_retrieval_erratum.json',{'status':'SOURCE_METADATA_ERRATUM_BEFORE_FIRST_HPG_RETRIEVAL',
        'parent_lock_sha256':sha(V1/'research_target_lock.json'),'changes':changes,
        'questions_unchanged':True,'IDs_category_evidence_IDs_order_unchanged':True,
        'answer_changes':{'HPG_H1_042':'Bổ sung ngoại lệ khoản vay riêng xây dựngTSCĐ/BĐSđầu tưdưới12tháng cóngaytrongtext115; khôngđổiquestion/evidence.'},
        'numeric_answers_unchanged':True,'operation_change':{'HPG_H1_029':'share_percentage -> ratio_percentage đúngnghĩanợ/vốnchủ; formula arithmetic/result khôngđổi'},
        'metadata_change':'Mỗi component/evidence/calculationinput nhậnperiodriêngchínhxác thayvìlistperiodchung ởQA16/20/23/24/26/35.',
        'predictions_read':False,'retrieval_started':False,'canonical_sources_modified':False,'parent_v1_preserved':True})
    write('gold_draft_validation.json',{'status':'PASS_DETERMINISTIC_SOURCE_ONLY_DRAFT_VALIDATION',
        'qa_count':50,'unique_ids':50,'category_counts':module.COUNTS,'calculation_traces':7,'decimal_recomputation_matches':7,
        'source_identity_verification':'PASS','canonical_ID_quote_page_row_col_checks':'PASS',
        'individual_calculation_input_periods':'PASS','question_projection_exact_parent':True,
        'human_review_accepted':False,'parser_quality':'LOCALIZED_CORRUPTION_RECORDED_NOT_GLOBAL_PASS'})
    report='''# HPG source-only DEV target v2: erratum trước retrieval\n\nV1 giữ nguyênbyte/hash. V2 gán kỳ riêng cho mỗi operand/component ở các QA so sánh nhiều kỳ, sửa nhãn operation của tỷlệ nợ/vốnchủ từshare_percentage thànhratio_percentage (số và công thức chia% không đổi), và bổ sung đầyđủ ngoại lệ vốn hóa khoản vay riêng xây dựngdưới12tháng có trongtext115 cho đápánHPG042.\n\nKhông đổi50question,ID,category,evidenceIDs/order hoặc50inferenceprojectionbytes. Không xem candidates/predictions và không gọiAPI. Thayđổi có sourcebasis và thực hiện trướcHPGretrievaltheoxácnhận củaorchestrator.\n\n50QA theo15/8/7/5/10/5,7Decimaltraceskhớp; individualperiods đãkiểm. Đây làAI-authored provisional DEVtarget, human reviewpending. Xemv1gold_human_review.md, pdf_visual_review.json (26physicalpages), source_quality_issues.json: sourceparser có2localizedcorruptions khôngsửa.\n\nTargetlockv2 làauthoritychoexperimentHPGmới, khôngphảifinalGoldhayhumanacceptance. FPTchưa mở.\n'''
    with (OUT/'gold_human_review.md').open('x',encoding='utf8') as f:f.write(report)
    write('gold_authoring_access_log.json',{'stage':'SOURCE_ONLY_ERRATUM_BEFORE_HPG_RETRIEVAL',
        'reads':[str(V1/'research_target_lock.json'),str(V1/'qa_gold_hpg_draft.jsonl'),str(registry_path),str(OWN/'scripts/author_hpg_gold_v1.py')],
        'hash_only_source_pin_reads':list(source_pins),'forbidden_inference_reads':0,'Gemini_calls':0,'FPT_reads':0,
        'source_visual_basis_parent_lock_sha256':sha(V1/'research_target_lock.json'),
        'limit':'Explicitcodepathandagentdeclaration,notOSsandbox'})
    lock={**v1lock,'version':2,'parent_research_target_lock_path':str(V1/'research_target_lock.json'),
        'parent_research_target_lock_sha256':sha(V1/'research_target_lock.json'),
        'created_at':datetime.now(timezone.utc).isoformat(),'gold_draft_path':str(OUT/'qa_gold_hpg_draft.jsonl'),
        'gold_draft_sha256':sha(OUT/'qa_gold_hpg_draft.jsonl'),
        'questions_inference_path':str(OUT/'questions_inference.jsonl'),
        'questions_inference_sha256':sha(OUT/'questions_inference.jsonl'),
        'artifact_pins':{p.relative_to(OUT).as_posix():sha(p) for p in OUT.iterdir() if p.is_file()}}
    write('research_target_lock.json',lock)
    for rel,h in v1lock['artifact_pins'].items():assert sha(V1/rel)==h,rel
    print(json.dumps({'lock_path':str(OUT/'research_target_lock.json'),
        'lock_sha256':sha(OUT/'research_target_lock.json'),'gold_draft_sha256':lock['gold_draft_sha256'],
        'questions_inference_sha256':lock['questions_inference_sha256'],'qa_count':50,'changed_records':changes},ensure_ascii=False))


if __name__=='__main__':main()
