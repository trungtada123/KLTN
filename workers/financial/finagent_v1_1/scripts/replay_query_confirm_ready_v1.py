"""Replay both locked rounds with exact raw requests, never regenerate."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from finagent_query_confirm_ready import core
from finagent_query_confirm import core as v3
from finagent_query_confirm_fixed import core as v31

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/query_confirm_release_20261102_a'

def read(p):
    return json.loads(p.read_text(encoding='utf8'))

def rows(p):
    return [json.loads(x) for x in p.read_text(encoding='utf8').splitlines() if x.strip()]

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def replay(old, original_core, count):
    lock = read(old / 'predictions_lock.json')
    assert all(sha(old / (name+'.jsonl')) == lock[name+'_sha256'] for name in ('outcomes','http_trace'))
    contexts, trace = read(old / 'source_contexts.json'), rows(old / 'http_trace.jsonl')
    identities = {}
    for r in rows(old / 'outcomes.jsonl'):
        for stage,s in r['stages'].items():
            d = s.get('decision') or {}
            identities[(d.get('session_id'),d.get('revision'))] = (r['case_id'],stage,r['group'])
    receipts = []
    for d in (old / 'provider/records').iterdir():
        if d.is_dir():
            started, terminal = read(d / 'attempt_01_started.json'),read(d / 'terminal.json')
            assert terminal['api_ok'] and terminal['http_status'] == 200
            receipts.append((started['call_index'],d,started,terminal))
    receipts.sort(key=lambda x:x[0])
    assert len(trace) == len(receipts) == count
    assert [x[0] for x in receipts] == list(range(1,count+1))
    sessions, records = {}, []
    for http,(index,d,started,terminal) in zip(trace,receipts):
        assert http['http_status'] == 200
        body, decision = http['body'],http['decision']
        doc = body['document_id']
        if http['path'].endswith('/interpret'):
            question,history = body['question'],[]
            if body.get('context_session_id'):
                prior = sessions[body['context_session_id']]
                history = [{'kind':'confirmed_intent','document_id':doc,'confirmed':True,
                    'original_question':prior['question'],'resolved_question':prior['decision']['resolved_question'],
                    'facts':deepcopy(prior['facts']),'slots':deepcopy(prior['facts'])}]
            session = {'question':question,'history':history}
            sessions[decision['session_id']] = session
        else:
            assert http['path'].endswith('/resolve') and body.get('free_text')
            session = sessions[body['session_id']]
            question = session['question']
            session['history'].append({'kind':'user_clarification','value':body['free_text'],
                'confirmed':True,'document_id':doc,'origin':'USER_FREE_TEXT'})
            history = session['history']
        packet = core.make_request(question,contexts[doc],history)
        encoded = json.dumps(packet,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf8')
        assert hashlib.sha256(encoded).hexdigest() == started['request_sha256'],('REQUEST_DRIFT',index)
        result = core.validate_reply(terminal['text'],question,contexts[doc],history)
        old_result = original_core.validate_reply(terminal['text'],question,contexts[doc],history)
        assert old_result['action'] == decision['action'] and old_result['facts'] == http['server_facts']
        identity,stage,group = identities[(decision['session_id'],decision['revision'])]
        records.append({'case_id':identity,'stage':stage,'group':group,'call_index':index,
            'document_id':doc,'question':question,'original_action':decision['action'],
            'ready_action':result['action'],'ready_result':result,
            'request_sha256_match':True,'terminal_sha256':sha(d / 'terminal.json')})
        session.update(decision=decision,facts=old_result['facts'])
    review = read(old / 'gate_review.json')
    correct = {r['case_id'] for r in review['records'] if r.get('complete_intent_correct') or r.get('verdict') == 'PASS'}
    lost = [r['case_id'] for r in records if r['case_id'] in correct and r['original_action']=='SEARCH' and r['ready_action']!='SEARCH']
    initial = {r['case_id']:r for r in records if r['stage']=='initial'}
    corrected = {identity: initial[identity]['ready_action'] == expected for identity,expected in
        [('confirm_sawaco_flow_02','SEARCH'),('confirm_hpg_flow_10','SEARCH'),
         ('confirm_acb_followup_08','SEARCH'),('confirm_hpg_ambiguous_11','CLARIFY')]}
    assert not lost and all(corrected.values()),(lost,corrected)
    assert all(len(r['ready_result'].get('options',[])) <= 3 for r in records)
    return {'run':old.relative_to(ROOT).as_posix(),'requests':count,'all_requests_exact':True,
            'previously_correct_SEARCH_newly_blocked':lost,'four_bugs_corrected':corrected,
            'records':records}

def main():
    outputs = [replay(ROOT / 'runs/ai_query_confirm_pilot_20261102_a',v3,37),
               replay(ROOT / 'runs/query_confirm_fixed_pilot_20261102_a',v31,15)]
    first = outputs[0]['records']
    groups = {}
    for r in first:
        groups.setdefault(r['case_id'],{})[r['stage']]=r
    known = [s for s in groups.values() if s['initial']['group']=='regression']
    assert len(known) == 10
    assert all(s['initial']['ready_action']=='CLARIFY' and s['resolve']['ready_action']=='SEARCH' for s in known)
    report = {'status':'PASS_EXACT_REPLAY_NOT_NEW_INFERENCE','created_at':datetime.now(timezone.utc).isoformat(),
        'requests_reconstructed':52,'known_ambiguity_dialogues_preserved':10,
        'four_software_bugs_corrected_in_both_rounds':True,'correct_SEARCH_newly_blocked':0,
        'max_options':3,'model_calls':0,'retrieval_calls':0,'Gold_reads':0,'FPT_reads':0,
        'claim':'Source/history-bound regression replay, not independent model performance or financial accuracy.',
        'outputs':outputs}
    with (RUN / 'locked_proposal_replay.json').open('x',encoding='utf8') as f:
        json.dump(report,f,ensure_ascii=False,indent=2);f.write('\n')
    print(json.dumps({k:v for k,v in report.items() if k!='outputs'}))

if __name__=='__main__':
    main()
