"""Gold-free read-only workbench for an already joint-locked 300-output suite.

Projection does not rerun parsers, arithmetic, retrieval, inference or review.
The unchanged old renderer's sanitizer and common source/answer schema are reused.
"""
from copy import deepcopy
from hashlib import sha256
import argparse
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(OWN / 'scripts'))
from build_citation_answer_workbench_v1 import (PAGE as BASE_PAGE, VERSION as BASE_VERSION,
    normalize_payload, encode_payload, source_html, _pdf_metadata)
from prepare_citation_answer_workbench_v1 import project_answer, register_pdf
from source_id_contract_v1 import validate_prepared_input, _fingerprint

VERSION = 'SOURCE_ID_DECIMAL_WORKBENCH_V1'
ARMS = ('source_id', 'source_decimal')
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
MATERIALIZATION = 'APPLICATION_MATERIALIZED_FROM_MODEL_SELECTED_IDS'
HASH = re.compile(r'^[0-9a-f]{64}$')
SECRET = re.compile(r'api[_-]?key|authorization|password|access[_-]?token|refresh[_-]?token|client[_-]?secret', re.I)
PROHIBITED = {'category', 'evaluation', 'correctness', 'verdict', 'expected_answer', 'expected_trace',
              'answer_components', 'trap_note', 'review_dataset', 'adjudication'}
TRACE_FIELDS = {'classification', 'operation', 'operands', 'formula', 'result', 'unrounded_result',
    'result_unit', 'result_unit_display', 'rounding', 'arithmetic_status', 'executor_status', 'errors',
    'semantic_verified', 'human_review_required', 'automatic_release_authorized', 'backend_provenance'}
LOCATOR_FIELDS = {'source_document_id', 'page', 'pdf_page', 'table_id', 'row', 'col', 'cell_id', 'block_id', 'grounding', 'locator_precision'}
STATE_FIELDS = {'status', 'value', 'reason', 'witnesses'}
VALUE_FIELDS = {'period_start', 'period_end', 'period_kind', 'dates', 'years', 'quarters', 'relative', 'cumulative', 'year'}
WITNESS_FIELDS = {'kind', 'source_unit_id', 'page', 'exact_quote', 'derivation_rule', 'source_document_id'}
PROVENANCE_FIELDS = {'classification', 'frozen_package_root', 'frozen_package_pins', 'source_provenance',
                     'planner_executed', 'arithmetic_context_override'}
RAW_PROHIBITED_KEY = re.compile(r'["\']([^"\'\r\n]+)["\']\s*:')


def require(ok, message):
    if not ok:
        raise ValueError('SOURCE_ID_DECIMAL_WORKBENCH: ' + message)


def _safe(value):
    """Reject annotation/secret field names, including valid JSON raw snapshots."""
    if isinstance(value, dict):
        for key, item in value.items():
            require(isinstance(key, str), 'non-string field')
            folded = key.casefold()
            require('gold' not in folded and folded not in PROHIBITED and not SECRET.search(key)
                    and 'adjudicat' not in folded, 'Gold/secret/evaluation field prohibited: ' + key)
            _safe(item)
    elif isinstance(value, list):
        for item in value:
            _safe(item)


def _fields(value, allowed, label):
    require(isinstance(value, dict), label + ' object required')
    _safe(value)
    require(set(value) <= allowed, label + ' unknown field: ' + ', '.join(sorted(set(value) - allowed)))


def _joint_gate(lock, *, qa_count=150):
    require(isinstance(lock, dict) and lock.get('PREDICTIONS_LOCKED') is True
        and lock.get('all300_before_new_Gold_evaluation') is True
        and type(lock.get('qa_count')) is int and lock['qa_count'] == qa_count
        and type(lock.get('arm_records')) is int and lock['arm_records'] == qa_count * 2
        and type(lock.get('Gold_content_reads')) is int and lock['Gold_content_reads'] == 0,
        'complete joint prediction lock with zero Gold reads required')


def _canonical_source(identity, prepared):
    require(isinstance(identity, str) and identity in prepared['source_catalog'], 'source ID outside actual input')
    return prepared['source_catalog'][identity]


def _locator(value, source):
    _fields(value, LOCATOR_FIELDS, 'locator')
    for key, item in value.items():
        require(item == source.get(key), 'cross-document/source locator drift: ' + key)
    grounding = value.get('grounding')
    if grounding is not None:
        _fields(grounding, LOCATOR_FIELDS - {'grounding'} | {'box', 'range'}, 'grounding')
        if 'box' in grounding:
            _fields(grounding['box'], {'xmin', 'xmax', 'ymin', 'ymax'}, 'grounding box')
        if 'range' in grounding:
            _fields(grounding['range'], {'start', 'end'}, 'grounding range')
    return deepcopy(value)


def _citation_sources(answer, prepared):
    groups = [answer.get('citations', [])]
    validation = answer.get('citation_validation')
    if isinstance(validation, dict):
        groups.append(validation.get('resolved_citations', []))
    for group in groups:
        require(isinstance(group, list), 'citation list')
        for citation in group:
            require(isinstance(citation, dict), 'citation object')
            _safe(citation)
            source = _canonical_source(citation.get('source_id'), prepared)
            require(citation.get('quote') == source['text'], 'full canonical citation quote drift')
            for key in LOCATOR_FIELDS:
                if key in citation:
                    require(citation[key] == source.get(key), 'cross-document/source citation locator drift: ' + key)


def _state(value, prepared):
    _fields(value, STATE_FIELDS, 'source state')
    require(value.get('status') in {'VERIFIED', 'UNRESOLVED', 'CONTRADICTED'}, 'source state status')
    if isinstance(value.get('value'), dict):
        _fields(value['value'], VALUE_FIELDS, 'source state value')
        for item in value['value'].values():
            require(not isinstance(item, dict) and (not isinstance(item, list) or all(
                isinstance(v, (str, int, bool)) or v is None for v in item)), 'nested source state value field')
    require(value.get('value') is None or isinstance(value['value'], (str, dict, bool, int)), 'source state value type')
    require(isinstance(value.get('reason'), str) and isinstance(value.get('witnesses'), list), 'source state reason/witnesses')
    for witness in value['witnesses']:
        _fields(witness, WITNESS_FIELDS, 'witness')
        source = _canonical_source(witness.get('source_unit_id'), prepared)
        require(witness.get('exact_quote') == source['text'] and witness.get('page') == source['page'], 'source witness quote/page drift')
        if 'source_document_id' in witness:
            require(witness['source_document_id'] == prepared['source_document_id'], 'cross-document witness')
    require(value['status'] != 'VERIFIED' or value.get('value') is not None and bool(value['witnesses']), 'verified state without witnesses')
    return deepcopy(value)


def _trace(value, prepared):
    if value is None:
        return None
    # Frozen package pin keys are code filenames (including gold_targets.py),
    # not answer annotation fields. Validate that archive as a hash map below;
    # exclude it before generic field scanning and never copy it to the UI.
    scan = dict(value) if isinstance(value, dict) else value
    provenance = value.get('backend_provenance') if isinstance(value, dict) else None
    if isinstance(provenance, dict):
        scan['backend_provenance'] = {k: v for k, v in provenance.items() if k != 'frozen_package_pins'}
    _fields(scan, TRACE_FIELDS, 'calculation trace')
    require(isinstance(value.get('operands'), list) and isinstance(value.get('errors'), list), 'trace operands/errors')
    result = deepcopy(value)
    for key in ('classification', 'operation', 'formula', 'result', 'unrounded_result', 'result_unit', 'result_unit_display', 'arithmetic_status', 'executor_status'):
        require(value.get(key) is None or isinstance(value[key], str), 'trace scalar field: ' + key)
    for error in value['errors']:
        _fields(error, {'code'}, 'trace error')
        require(isinstance(error.get('code'), str), 'trace error code')
    rounding = value.get('rounding')
    if rounding is not None:
        _fields(rounding, {'decimal_places', 'policy', 'mode', 'precision'}, 'rounding')
        places = rounding.get('decimal_places')
        require(places is None or type(places) is int and 0 <= places <= 8, 'rounding decimal places')
        require(rounding.get('mode') == 'ROUND_HALF_UP' and rounding.get('precision') == 50, 'rounding context')
    for operand in result['operands']:
        _fields(operand, {'role', 'source_id', 'raw_text', 'decimal_value', 'locator', 'period', 'unit', 'scope'}, 'operand')
        source = _canonical_source(operand.get('source_id'), prepared)
        require(operand.get('raw_text') == source['text'], 'operand source raw text drift')
        require(isinstance(operand.get('role'), str) and (operand.get('decimal_value') is None or isinstance(operand['decimal_value'], str)), 'operand role/Decimal value')
        operand['locator'] = _locator(operand.get('locator'), source)
        for dimension in ('period', 'unit', 'scope'):
            operand[dimension] = _state(operand.get(dimension), prepared)
    if provenance is not None:
        _fields(scan['backend_provenance'], PROVENANCE_FIELDS, 'backend provenance')
        override = provenance.get('arithmetic_context_override')
        if override is not None:
            _fields(override, {'precision', 'rounding'}, 'backend context')
        pins = provenance.get('frozen_package_pins')
        if pins is not None:
            require(isinstance(pins, dict) and all(isinstance(k, str) and isinstance(v, str)
                and HASH.fullmatch(v) for k, v in pins.items()), 'backend pins field')
        source_provenance = provenance.get('source_provenance')
        if source_provenance is not None:
            _fields(source_provenance, {'classification', 'artifact', 'artifact_sha256', 'fragments', 'transformation'}, 'source provenance')
            for fragment in source_provenance.get('fragments', []):
                _fields(fragment, {'name', 'kind', 'source_line', 'sha256'}, 'source provenance fragment')
        result['backend_provenance'] = {k: deepcopy(provenance[k]) for k in
            ('classification', 'planner_executed', 'arithmetic_context_override') if k in provenance}
    result.update(semantic_verified=False, human_review_required=True, automatic_release_authorized=False)
    return result


def _project(row, prepared):
    answer = project_answer(row)
    _citation_sources(answer, prepared)
    # Common projector keeps exact actual status/text, including invalid drafts.
    answer.update(citation_materialization=MATERIALIZATION, semantic_answer_verified=False,
                  human_review_required=True, automatic_release_authorized=False)
    raw = row.get('raw_model_output')
    if raw is not None:
        if isinstance(raw, str):
            # Invalid JSON must not bypass prohibited-field checks in diagnostics.
            for key in RAW_PROHIBITED_KEY.findall(raw):
                _safe({key: None})
            try:
                _safe(json.loads(raw))
            except (json.JSONDecodeError, RecursionError, OverflowError):
                pass
        else:
            _safe(raw)
        answer['raw_model_output'] = deepcopy(raw)
    if 'claims' in row:
        _safe(row['claims'])
        answer['claims'] = deepcopy(row['claims'])
    if 'calculation_trace' in row:
        answer['calculation_trace'] = _trace(row['calculation_trace'], prepared)
    _safe(answer)
    return answer


def compose_payload(prepared, outcomes, lock, locksha, *, expected_qa_count=150):
    """Pure projection; synthetic counts are explicit. Production API always150."""
    _joint_gate(lock, qa_count=expected_qa_count)
    require(isinstance(locksha, str) and HASH.fullmatch(locksha), 'joint lock SHA256')
    datasets = prepared.get('datasets')
    require(isinstance(datasets, dict) and tuple(datasets) == DATASETS, 'dataset identity/order')
    qa = [(ds, q) for ds, data in datasets.items() for q in data['questions']]
    require(len(qa) == expected_qa_count and len({q['qa_id'] for _, q in qa}) == len(qa), 'unique question matrix count')
    require(isinstance(outcomes, list) and len(outcomes) == 2 * len(qa), 'incomplete outcomes')
    bykey = {}
    for arm_index, arm in enumerate(ARMS):
        for index, (ds, question) in enumerate(qa, 1):
            row = outcomes[arm_index * len(qa) + index - 1]
            expected = {'record_id': f'{"a" if arm_index == 0 else "b"}_{arm}_{index:04d}',
                'dataset': ds, 'qa_id': question['qa_id'], 'question': question['question'], 'arm': arm}
            require(isinstance(row, dict) and all(row.get(k) == v for k, v in expected.items()), 'terminal matrix order/identity drift')
            case = datasets[ds]['cases'][question['qa_id']]
            require(row.get('request_sha256') == case['request_sha256'][arm]
                and row.get('context_sha256') == case['prepared']['context_sha256'], 'terminal request/context hash drift')
            # Annotations that are operationally present but never shown are not
            # copied. Reject unexpected Gold/secret fields anywhere else.
            # Trace has its own complete schema and archival-provenance boundary.
            _safe({k: v for k, v in row.items() if k not in {'content_semantic_verdict', 'calculation_trace'}})
            bykey[ds, question['qa_id'], arm] = row
    result = {'schema_version': BASE_VERSION, 'arms': list(ARMS), 'prediction_lock': {
        'PREDICTIONS_LOCKED': True, 'sha256': locksha, 'qa_count': len(qa), 'arm_records': len(outcomes)}, 'datasets': {}}
    extras = {}
    for ds, data in datasets.items():
        rows = []
        for question in data['questions']:
            require(set(question) == {'qa_id', 'question'}, 'question field projection')
            qid = question['qa_id']; case = data['cases'][qid]; p = case['prepared']
            validate_prepared_input(p)
            require(p.get('qa_id') == qid and p['source_document_id'] == data['source_document_id'], 'prepared QA/document drift')
            source = p['evidence_payload']; require(source.get('question') == question['question'] == case['question'], 'prepared question drift')
            expected_contents = [{'role': 'user', 'parts': [{'text': p['user_prompt']}]}]
            for arm in ARMS:
                body = case['request_bodies'][arm]
                require(body.get('contents') == expected_contents and _fingerprint(body) == case['request_sha256'][arm], 'actual request body/hash drift')
            hits, evidence = case['hits'], source.get('evidence_top5')
            require(isinstance(evidence, list) and len(hits) == len(evidence) == 5
                and all(h.get('chunk_id') == e.get('evidence_id') and h.get('content') == e.get('text')
                    and h.get('page') == e.get('page') for h, e in zip(hits, evidence)), 'actual Top5 evidence drift')
            context, seen = [], set()
            for item in (item for e in evidence for item in e['source_context']['items']):
                _safe(item)
                if 'source_document_id' in item:
                    require(item['source_document_id'] == p['source_document_id'], 'cross-document context')
                signature = (item.get('source_unit_id'), item.get('quote'))
                if signature not in seen:
                    seen.add(signature); context.append(deepcopy(item))
            answers = {arm: _project(bykey[ds, qid, arm], p) for arm in ARMS}
            extras[ds, qid] = answers
            rows.append({**question, 'hits': deepcopy(hits), 'context': context, 'answers': answers})
        result['datasets'][ds] = {'source_document_id': data['source_document_id'], 'rows': rows}
        if 'pdf' in data and isinstance(data['pdf'], dict) and 'href' in data['pdf']:
            result['datasets'][ds]['pdf'] = _pdf_metadata(data['pdf'], data['source_document_id'])
    # Existing common normalizer validates Top5, PDF safety, counts and sources.
    clean = normalize_payload(result, expected_qa_count=expected_qa_count)
    clean['schema_version'] = VERSION
    for ds, data in clean['datasets'].items():
        for row in data['rows']:
            for arm, answer in extras[ds, row['qa_id']].items():
                row['answers'][arm].update({k: deepcopy(answer[k]) for k in
                    ('citation_materialization', 'semantic_answer_verified', 'human_review_required',
                     'automatic_release_authorized', 'raw_model_output', 'calculation_trace') if k in answer})
                if 'claims' in answer:
                    row['answers'][arm]['claims'] = deepcopy(answer['claims'])
    _safe(clean)
    return clean


TRACE_JS = r'''
function decimalPanel(parent,a,pdf){
parent.append(node('p','APPLICATION_MATERIALIZED_FROM_MODEL_SELECTED_IDS · Backend lấy nguyên văn từ IDs model chọn. Đây không phải quote model tự chép.','meta'));
const t=a.calculation_trace;if(t){const box=node('section',undefined,'citation decimal-trace');box.append(node('h3','Decimal · backend trace'),node('span',t.arithmetic_status||'NOT_EXECUTED','badge pending'));
for(const [label,key]of [['Operation','operation'],['Công thức','formula'],['Backend result','result'],['Chưa làm tròn','unrounded_result'],['Native result unit','result_unit'],['Đơn vị hiển thị','result_unit_display']])box.append(node('div',label+': '+(t[key]===null||t[key]===undefined?'UNKNOWN':t[key]),'quote'));
box.append(node('pre','Rounding: '+JSON.stringify(t.rounding,null,2)));
for(const o of t.operands||[]){const op=node('div',undefined,'context');op.append(node('b',o.role+' · '+o.source_id),node('div','Raw source text: '+o.raw_text,'quote'),node('div','Decimal value: '+(o.decimal_value===null?'UNKNOWN':o.decimal_value),'quote'),node('pre',JSON.stringify(o.locator,null,2)));pdfLink(op,pdf,o.locator&&o.locator.page);
for(const dim of ['period','unit','scope']){const s=o[dim];op.append(node('div',dim+': '+s.status+' · '+(s.value===null?'UNKNOWN':JSON.stringify(s.value))+' · '+s.reason,'meta'));for(const w of s.witnesses||[]){op.append(node('b',w.source_unit_id+' · Trang '+w.page),node('div',w.exact_quote,'quote'),node('pre',JSON.stringify({kind:w.kind,derivation_rule:w.derivation_rule,source_document_id:w.source_document_id},null,2)));pdfLink(op,pdf,w.page);}}
box.append(op);}if(t.errors&&t.errors.length)box.append(node('pre',JSON.stringify(t.errors,null,2)));const detail=node('details');detail.append(node('summary','Backend trace nguyên bản · provenance gọn'),node('pre',JSON.stringify(t,null,2)));box.append(detail);parent.append(box);}
if(a.claims!==undefined){const claims=node('details');claims.append(node('summary','Claims và source IDs model đã chọn'),node('pre',JSON.stringify(a.claims,null,2)));parent.append(claims);}
if(a.raw_model_output!==undefined){const raw=node('details');raw.append(node('summary','Model raw proposal · chỉ để chẩn đoán'),node('pre',typeof a.raw_model_output==='string'?a.raw_model_output:JSON.stringify(a.raw_model_output,null,2)));parent.append(raw);}}
'''
PAGE = BASE_PAGE.replace('FinAgent · câu trả lời và nguồn', 'FinAgent · Source-ID và Decimal')
PAGE = PAGE.replace('</style>', '.cols>section{min-width:0}.meta,.badge,h3{overflow-wrap:anywhere}.toolbar>*{max-width:100%}</style>')
PAGE = PAGE.replace('<option value="INVALID">', '<option value="REVIEW">Có NEEDS_REVIEW</option><option value="INVALID">')
PAGE = PAGE.replace("state==='ABSTAIN'?abstain(a):a.citation_validation", "state==='ABSTAIN'?abstain(a):state==='REVIEW'?a.status==='NEEDS_REVIEW':a.citation_validation")
PAGE = PAGE.replace('Trang không tự duyệt, sửa đáp án, tính lại số hoặc gọi model.',
    'Operation hoặc source do model chọn vẫn có thể sai dù citation hợp lệ và số học đúng. UNKNOWN/UNRESOLVED là chưa có chứng cứ xác minh. Luôn cần người kiểm. Trang không tự duyệt, sửa đáp án, tính lại số hoặc gọi model.')
PAGE = PAGE.replace('function show(){', TRACE_JS + '\nfunction show(){')
PAGE = PAGE.replace('const v=a.citation_validation;', 'decimalPanel(panel,a,doc.pdf);const v=a.citation_validation;')
PAGE = PAGE.replace("a.answer_text||'Chưa có answer_text.'", 'a.answer_text')
PAGE = PAGE.replace('Citations model trả nguyên bản', 'Citations ứng dụng materialize từ IDs model chọn')


def load_run(suite):
    # Deliberately late: never call runner.load until the complete joint gate.
    from run_source_id_decimal_v1 import load
    return load(suite)


def _required_pins(pins, required):
    require(isinstance(pins, dict) and set(required) <= set(pins), 'required terminal chain artifact pins missing')


def _chain_gate(suite, lock):
    """Hash all output bytes but decode only integrity metadata before loader."""
    from run_context_retrieval_experiment_v1 import read, verify_artifacts, sha
    joint = lock.get('artifact_pins')
    _required_pins(joint, {'prepared_lock.json', 'preregistration.json', 'prepared.json',
        'terminal_outcomes.jsonl', 'transport_verification.json', *(arm + '/prediction_lock.json' for arm in ARMS)})
    require(lock.get('prepared_lock_sha256') == sha(suite / 'prepared_lock.json'), 'joint prepared lock drift')
    verify_artifacts(suite, joint)
    prepared_lock = read(suite / 'prepared_lock.json')
    require(prepared_lock.get('PREPARED_INPUTS_LOCKED') is True and prepared_lock.get('qa_count') == 150
        and prepared_lock.get('arm_records') == 300, 'prepared lock matrix drift')
    _required_pins(prepared_lock.get('artifact_pins'), {'preregistration.json', 'prepared.json'})
    verify_artifacts(suite, prepared_lock['artifact_pins'])
    model = lock.get('actual_model_version')
    verification = read(suite / 'transport_verification.json')
    require(isinstance(model, str) and bool(model.strip()) and verification.get('terminal_count') == 300
        and verification.get('local_JSON_body_hash_verified') is True
        and verification.get('actual_model_version') == model, 'all300 transport verification/model drift')
    armlocks = {}
    for arm, prefix in zip(ARMS, ('a', 'b')):
        folder = suite / arm; alock = read(folder / 'prediction_lock.json')
        require(alock.get('PREDICTIONS_LOCKED') is True and alock.get('qa_count') == 150 and alock.get('arm') == arm
            and alock.get('Gold_content_reads') == 0 and alock.get('suite_sha256') == lock['prepared_lock_sha256']
            and alock.get('actual_model_version') == model and alock.get('all_failures_retained') is True
            and alock.get('selective_rerun') is False, 'arm150 lock/model/suite/noGold drift')
        checkpoints = {f'checkpoints/{prefix}_{arm}_{i:04d}.json' for i in range(1, 151)}
        pins = alock.get('artifact_pins')
        _required_pins(pins, checkpoints | {'terminal_outcomes.jsonl', 'access_log.json'})
        require(all(joint.get(arm + '/' + relative) == digest for relative, digest in pins.items()), 'arm/joint artifact pins drift')
        verify_artifacts(folder, pins)
        require({p.relative_to(folder).as_posix() for p in (folder / 'checkpoints').rglob('*') if p.is_file()}
            == checkpoints, 'unlocked checkpoint files')
        shared = alock.get('shared_transport_prefix_pins')
        _required_pins(shared, {f'records/{prefix}_{arm}_{i:04d}/{name}' for i in range(1, 151)
                              for name in ('intent.json', 'terminal.json')})
        require(any(relative.startswith('states/state_') for relative in shared), 'shared transport prefix journal pins missing')
        if arm == ARMS[-1]:
            require(set(shared) == {relative[len('transport/'):] for relative in joint if relative.startswith('transport/')},
                'final shared transport prefix incomplete')
        require(all(joint.get('transport/' + relative) == digest for relative, digest in shared.items()), 'shared transport prefix/joint pin drift')
        verify_artifacts(suite / 'transport', shared)
        access = read(folder / 'access_log.json')
        require(access.get('Gold_content_reads') == 0 and access.get('denied_events') == []
            and access.get('FPT_opened') is False, 'arm source isolation failed')
        armlocks[arm] = alock
    require({p.relative_to(suite).as_posix() for p in (suite / 'transport').rglob('*') if p.is_file()}
        == {p for p in joint if p.startswith('transport/')}, 'unlocked transport files')
    return armlocks, verification


def _terminal_chain(suite, prepared, outcomes, preregistration, verification):
    """Compare actual artifacts, then replay transport receipts only; no answer parser."""
    from run_context_retrieval_experiment_v1 import read, sha, local
    import run_source_id_decimal_v1 as runner
    require(preregistration.get('transport') == runner.TRANSPORT_POLICY, 'transport policy drift')
    codepins = preregistration.get('code_pins')
    require(isinstance(codepins, dict), 'transport verification code pins missing')
    for name in ('run_source_id_decimal_v1.py', 'verify_citation_answer_run_v1.py', 'citation_transport_v1.py'):
        target = Path(__file__).resolve().with_name(name)
        require(any(local(path) == target and digest == sha(target) for path, digest in codepins.items()), 'transport verification code pin missing/drift: ' + name)
    expected = {}; offset = 0
    require(isinstance(outcomes, list) and len(outcomes) == 300, 'joint terminal matrix count')
    for arm in ARMS:
        matrix = runner.matrix_records(prepared, arm)
        armrows = read(suite / arm / 'terminal_outcomes.jsonl', True)
        paired = outcomes[offset:offset + 150]; offset += 150
        require(len(matrix) == len(armrows) == len(paired) == 150 and armrows == paired, 'joint/arm terminal content drift')
        for item, row in zip(matrix, paired):
            require(isinstance(row, dict) and all(row.get(k) == v for k, v in item.items()), 'terminal matrix order/identity drift')
            case = prepared['datasets'][item['dataset']]['cases'][item['qa_id']]
            require(row == read(suite / arm / 'checkpoints' / (item['record_id'] + '.json')), 'checkpoint/joint terminal drift')
            terminal = read(suite / 'transport' / 'records' / item['record_id'] / 'terminal.json')
            require(terminal == row.get('transport_result') and terminal.get('record_id') == item['record_id']
                and terminal.get('request_sha256') == row.get('request_sha256') == case['request_sha256'][arm], 'provider terminal/application identity drift')
            if terminal.get('status') == 'RESPONSE_COMPLETE':
                require(row.get('raw_model_output') == terminal.get('text', ''), 'provider terminal/model raw text drift')
            else:
                require(row.get('status') == 'OPERATIONAL_ERROR' and row.get('answer_text') == ''
                    and row.get('citations') == [], 'operational terminal application drift')
            expected[item['record_id']] = {'body': case['request_bodies'][arm], 'request_sha256': case['request_sha256'][arm],
                'input_token_estimate': case['input_token_estimates'][arm], 'terminal': terminal}
    from verify_citation_answer_run_v1 import verify_transport
    require(verify_transport(suite / 'transport', expected, runner.TRANSPORT_POLICY) == verification,
        'pinned all300 transport verification receipt drift')


def _register_local_pdf(metadata, document_id):
    # Reject UNC/network spellings before register_pdf can stat or hash a file.
    require(isinstance(metadata, dict) and isinstance(metadata.get('path'), str), 'local PDF path required')
    raw = metadata['path']
    require(not raw.startswith(('\\\\', '//')) and not raw.casefold().startswith(('file:', 'http:', 'https:')), 'network PDF path prohibited')
    path = Path(raw)
    require(path.is_absolute(), 'absolute local PDF path required')
    require(not urlsplit(path.as_uri()).netloc, 'network PDF path prohibited')
    return _pdf_metadata(register_pdf(metadata, document_id), document_id)


def build_workbench(suite, output):
    suite, output = Path(suite).resolve(), Path(output).resolve()
    require(not output.exists() and output.parent == OWN / 'runs' and output.name.startswith('source_id_decimal_workbench_'), 'append-only output boundary')
    require(suite.parent == OWN / 'runs' and suite.name.startswith('source_id_decimal_suite_'), 'suite boundary')
    lock_path = suite / 'prediction_lock.json'
    require(lock_path.is_file(), 'complete joint prediction lock missing')
    lock_blob = lock_path.read_bytes(); lock = json.loads(lock_blob)
    _joint_gate(lock)
    from run_context_retrieval_experiment_v1 import read, sha, write
    _, verification = _chain_gate(suite, lock)
    # This verifies prepared artifact/input/code/frozen pins before decoding outcomes.
    loaded, preregistration, prepared = load_run(suite)
    require(Path(loaded).resolve() == suite, 'loaded suite drift')
    outcomes = read(suite / 'terminal_outcomes.jsonl', True)
    _terminal_chain(suite, prepared, outcomes, preregistration, verification)
    locksha = sha256(lock_blob).hexdigest()
    payload = compose_payload(prepared, outcomes, lock, locksha)
    for ds, data in prepared['datasets'].items():
        payload['datasets'][ds]['pdf'] = _register_local_pdf(data['pdf'], data['source_document_id'])
    encoded = encode_payload(payload)
    html = PAGE.replace('__PAYLOAD__', encoded)
    output.mkdir()
    (output / 'index.html').write_text(html, encoding='utf8', newline='\n')
    manifest = {'status': 'OFFLINE_LOCKED_SOURCE_ID_DECIMAL_REVIEW_NOT_PRODUCTION', 'schema_version': VERSION,
        'qa_count': 150, 'arm_records': 300, 'prediction_lock_sha256': locksha,
        'prepared_lock_sha256': lock['prepared_lock_sha256'], 'terminal_outcomes_sha256': sha(suite / 'terminal_outcomes.jsonl'),
        'html_sha256': sha(output / 'index.html'), 'normalized_payload_sha256': sha256(encoded.encode('utf8')).hexdigest(),
        'Gold_content_reads': 0, 'new_model_API_calls': 0, 'semantic_answer_verified': False,
        'human_review_required': True, 'automatic_release_authorized': False, 'service_promoted': False,
        'PDF_hashes_verified': True, 'PDF_magic_verified': True, 'PDF_contents_decoded': False,
        'source_html_sanitized': True, 'citation_materialization': MATERIALIZATION,
        'input_code_frozen_pins_verified': True, 'arm_checkpoint_provider_terminal_parity_verified': True,
        'shared_transport_receipt_journal_verified': True, 'answer_parsers_or_arithmetic_rerun': False, 'FPT_opened': False}
    write(output / 'manifest.json', manifest)
    return {'workbench': str(output / 'index.html'), 'manifest': str(output / 'manifest.json'),
            'qa_count': 150, 'arm_records': 300, 'html_sha256': manifest['html_sha256'], 'prediction_lock_sha256': locksha}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', required=True); parser.add_argument('--output', required=True)
    args = parser.parse_args()
    print(json.dumps(build_workbench(args.suite, args.output), ensure_ascii=True))
