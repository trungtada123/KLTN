"""Chuẩn hóa copilot packet sau joint lock; không đọc Gold hoặc gọi API."""
from copy import deepcopy
from hashlib import sha256
import argparse
import json
from pathlib import Path
import sys

OWN=Path(__file__).resolve().parents[1]
ARMS=('plain','citation_only')
VERSION='CITATION_ANSWER_WORKBENCH_V1'


def require(ok,message):
    if not ok:raise ValueError('CITATION_UI_PACKET: '+message)


def digest_file(path):
    digest=sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):digest.update(block)
    return digest.hexdigest()


def register_pdf(metadata,document_id):
    require(isinstance(metadata,dict) and metadata.get('authorized') is True,'explicit PDF registration required')
    require(metadata.get('document_id')==document_id,'PDF document identity differs')
    path=Path(metadata.get('path',''))
    require(path.is_absolute() and path.is_file() and not path.is_symlink(),'canonical local PDF missing/aliased')
    require(path.suffix.casefold()=='.pdf' and all('fpt' not in p.casefold() for p in path.parts),'only authorized DEV PDFs')
    require(digest_file(path)==metadata.get('sha256'),'PDF hash drift')
    with path.open('rb') as stream:require(stream.read(5)==b'%PDF-','registered source is not PDF')
    return {'document_id':document_id,'sha256':metadata['sha256'],'authorized':True,'href':path.resolve().as_uri()}


def _is_citation(value):
    return isinstance(value,dict) and isinstance(value.get('source_id'),str) and isinstance(value.get('quote'),str)


def project_answer(row):
    transport=row.get('transport_result')
    transport=transport if isinstance(transport,dict) else {}
    answer={'status':row.get('status','UNKNOWN'),'answer_text':row.get('answer_text','')}
    require(isinstance(answer['status'],str) and isinstance(answer['answer_text'],str),'terminal answer/status malformed')
    model=transport.get('actual_model_version',transport.get('model_version'))
    if model is not None:answer['actual_model']=model if isinstance(model,str) else json.dumps(model,ensure_ascii=False)
    if row.get('error_type') or transport.get('error_type'):
        answer['error_type']=str(row.get('error_type') or transport['error_type'])
    if answer['status']=='OPERATIONAL_ERROR':
        answer['error_message']='Transport status: '+str(transport.get('status','UNKNOWN'))+'; HTTP: '+str(transport.get('http_status','UNKNOWN'))
    citations=row.get('citations',[])
    malformed=[]
    if not isinstance(citations,list):
        malformed.append(citations);citations=[]
    answer['citations']=[]
    for citation in citations:
        if _is_citation(citation):
            answer['citations'].append({k:deepcopy(citation[k]) for k in ('source_id','quote','claim_text') if k in citation})
        else:malformed.append(citation)
    if malformed:
        answer['error_type']='UI_PROJECTION_MALFORMED_CITATIONS'
        answer['error_message']='Không thay model output; citations không đúng schema: '+json.dumps(malformed,ensure_ascii=False,default=str)[:2000]
    validation=row.get('citation_validation')
    if isinstance(validation,dict):
        resolved=validation.get('resolved_citations',[])
        require(isinstance(resolved,list) and all(_is_citation(c) for c in resolved),'backend resolved citations malformed')
        # Giữ locator/quote đã kiểm; không tự gọi validator hoặc suy source mới.
        answer['citation_validation']={k:deepcopy(validation[k]) for k in ('valid','status','errors','resolved_citations') if k in validation}
        answer['citation_validation'].update(semantic_answer_verified=False,human_review_required=True,automatic_release_authorized=False)
    return answer


def compose_ui_payload(prepared,outcomes,prediction_lock,lock_sha256,*,expected_qa_count=150):
    require(prediction_lock.get('PREDICTIONS_LOCKED') is True and prediction_lock.get('all300_before_Gold') is True
            and prediction_lock.get('Gold_reads_before_lock')==0,'joint lock before Gold required')
    datasets=prepared.get('datasets');require(isinstance(datasets,dict) and datasets,'prepared dataset map')
    expected=[(ds,q,arm) for ds,data in datasets.items() for q in data['questions'] for arm in ARMS]
    count=sum(len(data['questions']) for data in datasets.values())
    require(count==expected_qa_count==prediction_lock.get('qa_count') and len(expected)==prediction_lock.get('arm_records'), 'matrix count differs')
    require(isinstance(outcomes,list) and len(outcomes)==len(expected),'incomplete outcomes')
    bykey={}
    for i,(row,(ds,q,arm)) in enumerate(zip(outcomes,expected),1):
        require(isinstance(row,dict) and row.get('record_id')==f'{i:04d}' and row.get('dataset')==ds
                and row.get('qa_id')==q['qa_id'] and row.get('question')==q['question'] and row.get('arm')==arm,'terminal matrix identity/order differs')
        bykey[ds,q['qa_id'],arm]=row
    result={'schema_version':VERSION,'arms':list(ARMS),'prediction_lock':{
        'PREDICTIONS_LOCKED':True,'sha256':lock_sha256,'qa_count':count,'arm_records':len(outcomes)},'datasets':{}}
    for ds,data in datasets.items():
        rows=[]
        for q in data['questions']:
            case=data['cases'][q['qa_id']];source=case['prepared']['evidence_payload']
            require(source['question']==q['question'],'prepared question differs')
            hits=case['hits'];evidence=source['evidence_top5']
            require(len(hits)==len(evidence)==5 and all(h['chunk_id']==e['evidence_id'] and h['content']==e['text']
                and h['page']==e['page'] for h,e in zip(hits,evidence)),'actual Top5 evidence differs')
            context=[];seen=set()
            for e in evidence:
                for item in e['source_context']['items']:
                    signature=(item.get('source_unit_id'),item.get('quote'))
                    if signature not in seen:seen.add(signature);context.append(deepcopy(item))
            rows.append({**q,'hits':deepcopy(hits),'context':context,
                'answers':{arm:project_answer(bykey[ds,q['qa_id'],arm]) for arm in ARMS}})
        result['datasets'][ds]={'source_document_id':data['source_document_id'],'rows':rows}
    return result


def load_run(run):
    # Import muộn: tests/pure projection không mở run hoặc secrets.
    sys.path.insert(0,str(OWN/'scripts'))
    from run_citation_answer_v1 import load
    return load(run)


def prepare_packet(run,output):
    output=Path(output).resolve()
    require(not output.exists() and output.parent==OWN/'runs' and output.name.startswith('citation_answer_ui_packet_'),'append-only output boundary')
    run,pr,prepared=load_run(run)
    from run_context_retrieval_experiment_v1 import read,write,verify_artifacts,artifact_pins
    lock_path=run/'prediction_lock.json';lock=read(lock_path)
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('all300_before_Gold') is True
            and lock.get('qa_count')==150 and lock.get('arm_records')==300,'all300 joint prediction lock required')
    require(lock['preregistration_sha256']==digest_file(run/'preregistration.json')
            and lock['prepared_lock_sha256']==digest_file(run/'prepared_lock.json'),'lock chain differs')
    verify_artifacts(run,lock['artifact_pins'])
    outcomes=read(run/'terminal_outcomes.jsonl',True)
    data=compose_ui_payload(prepared,outcomes,lock,digest_file(lock_path))
    for ds,source in prepared['datasets'].items():data['datasets'][ds]['pdf']=register_pdf(source['pdf'],source['source_document_id'])
    from build_citation_answer_workbench_v1 import normalize_payload
    # Strict safety schema refuses Gold/secrets/evaluation leakage before write.
    normalize_payload(data)
    output.mkdir()
    write(output/'payload.json',data)
    write(output/'manifest.json',{'status':'POSTLOCK_CITATION_ANSWER_UI_PACKET_NOT_EVALUATION',
        'qa_count':150,'arm_records':300,'prediction_lock_sha256':digest_file(lock_path),
        'source_run':str(run),'payload_sha256':digest_file(output/'payload.json'),
        'terminal_outcomes_sha256':digest_file(run/'terminal_outcomes.jsonl'),
        'source_input_pins':pr['input_pins'],'PDF_hashes_verified':True,
        'Gold_content_reads':0,'new_API_calls':0,'service_promoted':False})
    write(output/'packet_lock.json',{'UI_PACKET_LOCKED':True,'artifact_pins':artifact_pins(output),
        'source_prediction_lock_sha256':digest_file(lock_path)})
    return {'status':'PASS_CITATION_ANSWER_UI_PACKET','payload':str(output/'payload.json'),
        'payload_sha256':digest_file(output/'payload.json'),'qa_count':150,'arm_records':300}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run',required=True);p.add_argument('--output',required=True)
    a=p.parse_args();print(prepare_packet(a.run,a.output))
