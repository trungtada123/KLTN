"""Post-lock M2/B source-ID review; no model, API or numeric verdict inference.

Fresh packets use the actual selected-M1 input catalog. Gold and evaluation
references remain closed until the new runner verifies all150 locked outputs.
Single-arm adaptation reuses canonical/input/citation proof validators and the
existing source-ID metrics; human acceptance is never manufactured here.
"""
import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from html import escape
import importlib
import json
from pathlib import Path
import re
import sys
import types

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(OWN), str(OWN / 'scripts'), str(OWN / 'src')]
import review_source_id_decimal_v1 as prior
from compile_citation_answer_review_v1 import canonical_ref, input_ref, citation_ref
from run_context_retrieval_experiment_v1 import local, adapt_gold_schema

DATASETS = prior.DATASETS
ARM = 'source_decimal'
VERDICTS, SUPPORT = prior.VERDICTS, prior.SUPPORT
REVIEW_AUTHORITY = 'AI_ASSISTED_PROVISIONAL'


def require(ok, message):
    if not ok:
        raise ValueError('M2_SOURCE_DECIMAL_REVIEW: ' + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def write(path, value, lines=False, text=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    prior._write(path, value, lines=lines, text=text)


def boundary(output, *protected):
    out = Path(output).resolve()
    require(out.parent == OWN / 'runs' and out.name.startswith('m2_source_decimal_review_'), 'dedicated review output boundary')
    require(not out.exists(), 'preserve existing review output')
    for path in protected:
        path = Path(path).resolve()
        require(not out.is_relative_to(path) and not path.is_relative_to(out), 'output overlaps protected inputs')
    return out


def select_generation_verifier(reader, suite, lock, pr):
    """Select only the original pinned checker or an explicitly registered one.

    The operations checker repairs a receipt-order verifier defect, not model
    output. Its code, pre-Gold registration, original execution order and every
    already-completed receipt/checkpoint are pinned before loading that code.
    Absence of the pointer keeps the original strict path; malformed pointers
    never trigger a fallback or a relaxed gate.
    """
    suite = Path(suite).resolve()
    runner_path = OWN / 'scripts/run_m2_source_decimal_v1.py'
    expected_runner = pr.get('code_pins', {}).get(str(runner_path.resolve()))
    require(isinstance(expected_runner, str) and prior.sha_bytes(
        reader.raw(runner_path, 'HASH_ONLY_EXECUTING_RUNNER')) == expected_runner,
        'generation runner not pinned before API')
    pointer = lock.get('operations_verifier')
    require(pointer is not None, 'B requires preregistered round-robin verifier before all150 gate')
    require(isinstance(pointer, dict) and set(pointer) == {
        'path', 'sha256', 'registration_path', 'registration_sha256'}, 'invalid operations verifier pointer')
    require(all(isinstance(pointer[k], str) and pointer[k] for k in pointer), 'invalid operations verifier fields')
    for key in ('sha256', 'registration_sha256'):
        require(re.fullmatch(r'[a-f0-9]{64}', pointer[key]) is not None, 'invalid operations verifier hash')
    path = local(pointer['path'])
    registration_path = local(pointer['registration_path'])
    expected_path = (OWN / 'scripts/m2_source_decimal_finalizer_v1.py').resolve()
    require(path == expected_path and not path.is_symlink(), 'unrecognized operations verifier path')
    require(registration_path == (suite / 'operations/order_verifier_registration_v1.json').resolve()
            and not registration_path.is_symlink(), 'operations registration must be dedicated suite artifact')
    relative = registration_path.relative_to(suite).as_posix()
    require(lock.get('artifact_pins', {}).get(relative) == pointer['registration_sha256'],
            'operations registration not pinned by final prediction lock')
    raw = reader.raw(registration_path, 'HASH_ONLY_PRE_GOLD_OPERATIONS_REGISTRATION')
    require(prior.sha_bytes(raw) == pointer['registration_sha256'], 'operations registration hash drift')
    registration = prior.strict_json(raw.decode('utf-8-sig'))
    reader.reads[-1]['decoded'] = True
    require(registration.get('status') == 'B_OPS_REGISTERED_BEFORE_ANY_POST'
            and registration.get('Gold_content_reads') == 0 and registration.get('FPT_opened') is False
            and registration.get('created_before_Gold') is True, 'pre-Gold operations registration required')
    require(registration.get('original_prediction_registration_lock_sha256') == prior.sha_bytes(
        reader.raw(suite / 'registration_lock.json', 'HASH_ONLY_ORIGINAL_GENERATION_REGISTRATION')),
        'operations/original generation registration anchor drift')
    require(registration.get('fixed_record_order_sha256') == prior.sha_bytes(
        reader.raw(suite / 'execution_order.jsonl', 'HASH_ONLY_ORIGINAL_ROUND_ROBIN_ORDER')),
        'operations changed preregistered record order')
    pins = registration.get('code_pins')
    require(isinstance(pins, dict) and pins.get(str(path)) == pointer['sha256']
            and pins.get(str(runner_path.resolve())) == expected_runner
            and registration.get('generation_runner_sha256') == expected_runner,
            'operations checker/original runner pins missing')
    for filename, expected in pins.items():
        target = local(filename)
        require(target.is_relative_to(OWN) and target.name != '.env' and 'fpt' not in str(target).casefold()
                and not target.name.casefold().startswith('qa_gold'), 'forbidden operations code pin')
        require(isinstance(expected, str) and prior.sha_bytes(reader.raw(
            target, 'HASH_ONLY_REGISTERED_OPERATIONS_CODE')) == expected, 'operations code hash drift')
    for key in ('existing_completed_provider_terminal_pins', 'existing_checkpoint_pins'):
        values = registration.get(key)
        require(isinstance(values, dict), 'existing receipt/checkpoint pins required')
        if values:
            prior._verify_pins(reader, suite, values, 'HASH_ONLY_PRESERVED_PREEXISTING_RECEIPTS_AND_CHECKPOINTS')
    source = reader.raw(path, 'PINNED_OPERATIONS_VERIFIER_SOURCE')
    require(prior.sha_bytes(source) == pointer['sha256'], 'executing operations checker drift')
    module = types.ModuleType('m2_source_decimal_registered_operations_order_verifier')
    module.__file__ = str(path)
    module.__package__ = ''
    exec(compile(source, str(path), 'exec'), module.__dict__)
    verifier = getattr(module, 'verify_completed', None)
    require(callable(verifier), 'operations complete verifier required')
    return verifier


def suite_gate(reader, suite):
    """Cheap complete gate before import/verifier; no Gold content read here."""
    suite = Path(suite).resolve()
    require(suite.parent == OWN / 'runs' and suite.name.startswith('m2_source_decimal_'), 'candidate B suite boundary')
    lock = reader.read(suite / 'prediction_lock.json', 'PREDICTION_LOCK_GATE_ONLY')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('qa_count') == lock.get('arm_records') == 150
            and lock.get('Gold_content_reads') == 0 and lock.get('all150_before_Gold_evaluation') is True
            and lock.get('selective_requery') is False,
            'all150 prediction lock required before any Gold read')
    prior._verify_pins(reader, suite, lock.get('artifact_pins'),
                       required=('preregistration.json', 'terminal_outcomes.jsonl'))
    pr = reader.read(suite / 'preregistration.json', 'PINNED_GENERATION_PREREGISTRATION')
    verifier = select_generation_verifier(reader, suite, lock, pr)
    verified = verifier(suite)
    require(isinstance(verified, dict), 'invalid complete verification receipt')
    require(verified.get('status', '').startswith('PASS'), 'generation complete verification failed')
    integrity = verified.get('integrity')
    require(isinstance(integrity, dict) and integrity.get('status', '').startswith('PASS')
            and integrity.get('qa_count') == 150 and integrity.get('Gold_content_reads') == 0
            and integrity.get('FPT_opened') is False, 'complete runtime/source integrity required')
    # Decode actual inputs only after the complete generation verifier succeeds.
    source = Path(pr['source_input_run']).resolve()
    source_lock = reader.read(source / 'prepared_lock.json', 'ACTUAL_M2_INPUT_LOCK')
    require(source_lock.get('PREPARED_INPUTS_LOCKED') is True
            and source_lock.get('qa_count') == 150 and source_lock.get('arm_records') == 150,
            'actual150 source-ID input lock required')
    expected = pr.get('source_prepared_lock_sha256')
    require(pr.get('source_input_lock_sha256', expected) == expected, 'source input anchor aliases differ')
    require(isinstance(expected, str) and prior.sha_bytes(reader.raw(
        source / 'prepared_lock.json', 'HASH_ONLY_SOURCE_INPUT_LOCK')) == expected,
        'M2 source input anchor drift')
    prior._verify_pins(reader, source, source_lock['artifact_pins'], required=('preregistration.json', 'prepared.json', 'records.jsonl'))
    input_pr = reader.read(source / 'preregistration.json', 'ACTUAL_INPUT_PREREGISTRATION')
    data = reader.read(source / 'prepared.json', 'POST_ALL150_LOCK_ACTUAL_INPUTS')
    rows = reader.read(suite / 'terminal_outcomes.jsonl', 'POST_ALL150_LOCK_ACTUAL_ANSWERS', True)
    records = reader.read(source / 'records.jsonl', 'ACTUAL_INPUT_RECORD_ORDER', True)
    require(len(rows) == len(records) == 150 and tuple(data['datasets']) == DATASETS, 'complete150 data matrix required')
    for row, item in zip(rows, records):
        require(all(row.get(k) == v for k, v in item.items()) and item['arm'] == ARM, 'actual outcome order/identity drift')
        case = data['datasets'][item['dataset']]['cases'][item['qa_id']]
        require(row.get('question') == case['question']
                and row.get('request_sha256') == case['request_sha256'][ARM]
                and row.get('context_sha256') == case['prepared']['context_sha256'], 'actual answer/input drift')
    return lock, input_pr, data, rows, verified


def packet(ds, q, gold, case, answer, canonical_ids, registry, policy):
    require(set(q) == {'qa_id', 'question'} and gold.get('id', gold.get('qa_id')) == q['qa_id']
            and gold['question'] == q['question'], 'Gold/question identity or wording drift')
    require(answer.get('dataset') == ds and answer.get('qa_id') == q['qa_id'] and answer.get('arm') == ARM,
            'actual source-ID answer identity drift')
    sources = [deepcopy(registry[x]) for x in canonical_ids]
    tables = {(s.get('table') or {}).get('table_id') for s in sources}
    return {'dataset': ds, **deepcopy(q), 'category': gold.get('category', 'UNSPECIFIED'),
        'gold_record': deepcopy(gold), 'is_calculation': bool(gold.get('calculation')),
        'canonical_gold_source_ids': list(canonical_ids), 'canonical_gold_sources': sources,
        'gold_table_source_context': [deepcopy(s) for s in registry.values()
            if (s.get('table') or {}).get('table_id') in tables and (s.get('table') or {}).get('table_id') is not None],
        'source_catalog': deepcopy(case['prepared']['source_catalog']),
        'evidence_payload': deepcopy(case['prepared']['evidence_payload']),
        'hits': deepcopy(case['hits']), 'answers': {ARM: deepcopy(answer)},
        'source_requirement_policy': deepcopy(policy), 'evaluation_only': True,
        'review_authority': 'AI_ASSISTED_PROVISIONAL_NOT_HUMAN_ACCEPTANCE',
        'input_catalog_is_not_model_citation': True}


def annotation_template(packet):
    answer = packet['answers'][ARM]
    operational = (answer.get('status') in prior.OPERATIONAL
                   or answer.get('status') == 'CITATION_INVALID_DRAFT' and not answer.get('answer_text', '').strip())
    verdict = 'OPERATIONAL_ERROR' if operational else 'ABSTAIN' if answer.get('status') == 'ABSTAIN' else 'UNRESOLVED_REVIEW'
    support = 'NOT_APPLICABLE' if verdict in {'OPERATIONAL_ERROR', 'ABSTAIN'} else 'UNRESOLVED'
    return {'dataset': packet['dataset'], 'qa_id': packet['qa_id'], 'arm': ARM,
        'verdict': verdict, 'input_support': support, 'citation_support': support,
        'required_source_satisfaction': 'UNRESOLVED',
        'error_types': [], 'rationale': 'Lỗi vận hành được giữ theo terminal; chưa đánh giá nội dung.' if operational
            else 'Model từ chối; chưa phân xử input đủ hay thiếu.' if verdict == 'ABSTAIN'
            else 'PENDING_SOURCE_AND_ACTUAL_ANSWER_REVIEW',
        'source_refs': [], 'input_refs': [], 'citation_refs': [],
        'calculation_review': {axis: 'UNRESOLVED' if packet['is_calculation'] else 'NOT_APPLICABLE' for axis in prior.CALC_AXES},
        'human_verdict': None, 'authority': REVIEW_AUTHORITY}


def prepare(suite, output):
    suite = Path(suite).resolve()
    out = boundary(output, suite)
    reader = prior.Reader()
    lock, input_pr, data, outcomes, verified = suite_gate(reader, suite)
    # Only below this line may any Gold or policy source be decoded.
    policy = prior._policy(reader)
    from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports
    frozen, frozen_pins = verify_frozen_package(PROJECT)
    require(frozen_pins == input_pr['frozen_package_pins'], 'frozen evaluator/source identity drift')
    by_id = {(r['dataset'], r['qa_id']): r for r in outcomes}
    packets, source_index, gold_reads = [], [], []
    with _frozen_imports(frozen, frozen_pins):
        resolve = importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        for ds in DATASETS:
            d, cfg = data['datasets'][ds], input_pr['dataset_configs'][ds]
            path = local(cfg['gold_path'])
            raw = reader.raw(path, 'POST_ALL150_LOCK_GOLD_EVALUATION_ONLY')
            require(prior.sha_bytes(raw) == cfg['gold_sha256'], 'Gold hash drift')
            gold = [prior.strict_json(x) for x in raw.decode('utf-8-sig').splitlines() if x.strip()]
            reader.reads[-1]['decoded'] = True
            gold_reads.append({'path': str(path), 'sha256': cfg['gold_sha256'], 'after_all150_prediction_lock': True})
            registry_rows = reader.read(local(cfg['registry_path']), 'CANONICAL_SOURCE_REGISTRY_AFTER_LOCK', True)
            registry = {r['source_unit_id']: r for r in registry_rows}
            require(len(registry) == len(registry_rows), 'duplicate canonical source ID')
            ids = resolve(adapt_gold_schema(deepcopy(gold)), registry_rows)
            require([(g['id'], g['question']) for g in gold] == [(q['qa_id'], q['question']) for q in d['questions']], 'Gold question/order drift')
            for g, q in zip(gold, d['questions']):
                packets.append(packet(ds, q, g, d['cases'][q['qa_id']], by_id[ds, q['qa_id']], ids[q['qa_id']], registry, policy))
            source_index.extend({'dataset': ds, **row} for row in registry_rows)
    require(len(packets) == 150, 'exact150 review packets required')
    out.mkdir()
    write(out / 'packets.jsonl', packets, True)
    write(out / 'source_index.jsonl', source_index, True)
    write(out / 'annotation_template.jsonl', [annotation_template(p) for p in packets], True)
    write(out / 'source_policy.json', policy)
    write(out / 'generation_verification.json', verified)
    write(out / 'access_log.json', {'reads': reader.reads, 'Gold_reads': gold_reads,
          'Gold_in_inference': False, 'all150_prediction_lock_verified': True, 'API_calls': 0, 'FPT_opened': False})
    write(out / 'review.html', render_html(packets, None, None), text=True)
    write(out / 'packet_lock.json', {'PACKETS_LOCKED': True, 'qa_count': 150, 'terminal_count': 150,
          'prepared_arms': [ARM], 'created_at': now(), 'generation_joint_lock_verified': True,
          'generation_suite': str(suite), 'generation_prediction_lock_sha256': prior.sha_bytes((suite / 'prediction_lock.json').read_bytes()),
          'evaluation_tool_sha256': prior.sha_bytes(Path(__file__).read_bytes()),
          'legacy_source_review_helper_sha256': prior.sha_bytes((OWN / 'scripts/review_source_id_decimal_v1.py').read_bytes()),
          'artifact_pins': prior._pins(out), 'human_review_accepted': False})
    return {'status': 'M2_B150_REVIEW_READY_NOT_QUALITY_ACCEPTANCE', 'qa_count': 150,
            'packet_lock_sha256': prior.sha_bytes((out / 'packet_lock.json').read_bytes()), 'API_calls': 0}


def structural_recheck(answer, catalog, arm=ARM):
    """Keep A checks; v2 additionally cites exact witnessed rendered context.

    This is a format-specific proof rule, not a semantic or accuracy exception.
    Operand IDs must still match the raw model proposal exactly. Additional IDs
    are permitted only for the actual VERIFIED source witnesses in the trace.
    """
    errors = prior.structural_recheck(answer, catalog, arm)
    raw = prior._proposal(answer)
    if not isinstance(raw, dict) or raw.get('status') != 'CALCULATION':
        return errors
    from source_decimal_contract_v2 import citation_source_ids, render_trace
    trace = answer.get('calculation_trace')
    if not isinstance(trace, dict) or trace.get('result') is None:
        return errors
    try:
        proposed = raw['calculation']['operands']
        executed = trace['operands']
        require([(r['role'], r['source_id']) for r in proposed] ==
                [(r['role'], r['source_id']) for r in executed], 'raw operand IDs changed')
        for row in executed:
            source = catalog[row['source_id']]
            require(row['raw_text'] == source['text'], 'operand raw source text drift')
            for dimension in ('unit', 'period', 'scope'):
                state = row[dimension]
                require(state['status'] in ('VERIFIED', 'UNRESOLVED', 'CONTRADICTED'), 'invalid context status')
                if state['status'] == 'VERIFIED':
                    require(state.get('value') is not None and state.get('witnesses'), 'context lacks witnesses')
                    for witness in state['witnesses']:
                        actual = catalog[witness['source_unit_id']]
                        require(witness['exact_quote'] == actual['text'] and witness['page'] == actual['page'],
                                'context witness outside actual input')
        identities = citation_source_ids(trace)
        text = render_trace(trace)
        require(answer['answer_text'] == text and answer['claims'] == [{'text': text, 'source_ids': identities}],
                'rendered text or selected context IDs differ')
        require([c['source_id'] for c in answer['citations']] == identities, 'actual context citations differ')
    except (ValueError, KeyError, TypeError):
        return sorted(set(errors + ['V2_CONTEXT_CITATION_OR_RENDER_PROOF_INVALID']))
    return [e for e in errors if e != 'RAW_OPERAND_MATERIALIZATION_ID_MISMATCH']


def validate_annotations(packets, annotations, registries):
    require(isinstance(packets, list) and isinstance(annotations, list) and isinstance(registries, dict), 'packet/annotation/registry containers required')
    expected = [(p.get('dataset'), p.get('qa_id'), ARM) for p in packets]
    require(len(expected) == len(set(expected)) == 150 and [x[0] for x in expected] == [d for d in DATASETS for _ in range(50)], 'complete ordered150 packet matrix required')
    require(all(isinstance(a, dict) for a in annotations), 'annotation objects required')
    require([(a.get('dataset'), a.get('qa_id'), a.get('arm')) for a in annotations] == expected, 'complete ordered150 annotation matrix required')
    rows = []
    for p, a in zip(packets, annotations):
        catalog, registry = p.get('source_catalog'), registries.get(p['dataset'])
        require(isinstance(catalog, dict) and isinstance(registry, dict) and isinstance(p.get('gold_record'), dict), 'actual catalog and canonical registry required')
        require(set(p.get('answers', {})) == {ARM}, 'only actual candidate A answer required')
        answer = p['answers'][ARM]
        require(answer.get('status') in prior.TERMINAL and isinstance(answer.get('answer_text'), str), 'actual terminal status/text required')
        require(a.get('verdict') in VERDICTS and all(a.get(k) in SUPPORT for k in ('input_support', 'citation_support', 'required_source_satisfaction')), 'verdict/support taxonomy invalid')
        require(a.get('authority') == REVIEW_AUTHORITY and 'human_verdict' in a and a['human_verdict'] is None, 'human acceptance must remain pending')
        require(isinstance(a.get('rationale'), str) and bool(a['rationale'].strip()), 'review rationale required')
        errors = a.get('error_types')
        require(isinstance(errors, list) and all(isinstance(e, str) and re.fullmatch(r'[a-z][a-z0-9_]*', e) for e in errors)
                and len(errors) == len(set(errors)), 'unique error labels required')
        require(not any(k in a for k in ('used_evidence_labels', 'model_used_evidence', 'selected_plan_citations', 'citations')), 'invented model source usage forbidden')
        refs, inputs, cites = [a.get(k) for k in ('source_refs', 'input_refs', 'citation_refs')]
        require(all(isinstance(x, list) for x in (refs, inputs, cites)), 'explicit reference lists required')
        if a['verdict'] in prior.ANSWERED:
            require(bool(refs) and bool(answer['answer_text'].strip()), 'content verdict requires canonical refs and actual answer text')
        for ref in refs:
            canonical_ref(ref, registry)
        proof = [input_ref(r, catalog, registry) for r in inputs]
        for key in ('input_support', 'required_source_satisfaction'):
            require(a[key] not in {'COMPLETE', 'PARTIAL', 'CONTRADICTS'} or bool(proof), 'positive source support requires exact actual-input refs')
        policy = p.get('source_requirement_policy') or {}
        require(p['qa_id'] not in policy.get('applies_to', []) or a['required_source_satisfaction'] != 'NOT_APPLICABLE', 'explicit literal-note policy cannot be waived')
        actual_citations = [citation_ref(r, answer, catalog) for r in cites]
        require(len({r['citation_index'] for r in cites}) == len(cites), 'duplicate citation review index')
        if a['citation_support'] == 'COMPLETE':
            require(bool(actual_citations) and len(cites) == len(answer.get('citations', [])), 'COMPLETE must review all actually emitted citations')
        if not actual_citations:
            allowed = {'NONE', 'NOT_APPLICABLE'} if a['verdict'] in {'ABSTAIN', 'OPERATIONAL_ERROR', 'REVIEW_REQUIRED'} else {'NONE', 'UNRESOLVED'}
            require(a['citation_support'] in allowed, 'no support without emitted citation references')
        else:
            require(a['citation_support'] != 'NOT_APPLICABLE', 'actual citations cannot be N/A')
        operational = answer['status'] in prior.OPERATIONAL or answer['status'] == 'CITATION_INVALID_DRAFT' and not answer['answer_text'].strip()
        require(not operational or a['verdict'] == 'OPERATIONAL_ERROR', 'API/empty parse failure cannot become correct or abstain')
        require(a['verdict'] != 'OPERATIONAL_ERROR' or operational, 'valid answer cannot become operational failure')
        require(answer['status'] != 'ABSTAIN' or a['verdict'] in {'ABSTAIN', 'UNRESOLVED_REVIEW'}, 'actual abstention cannot become answered')
        require(a['verdict'] != 'ABSTAIN' or answer['status'] == 'ABSTAIN', 'backend/schema failure is not model abstention')
        require(a['verdict'] != 'REVIEW_REQUIRED' or answer['status'] == 'NEEDS_REVIEW', 'review-required verdict needs backend status')
        calc = p.get('is_calculation')
        require(type(calc) is bool and calc == bool(p['gold_record'].get('calculation')), 'calculation subset must be exact Gold label after lock')
        axes = a.get('calculation_review', {})
        require(isinstance(axes, dict) and set(axes).issubset(prior.CALC_AXES)
                and all(x in prior.CALC_JUDGMENTS for x in axes.values()), 'calculation review axes invalid')
        row = deepcopy(a)
        row.update(category=p.get('category', p['gold_record'].get('category', 'UNSPECIFIED')), is_calculation=calc,
            actual_answer=deepcopy(answer), verified_input_proofs=proof, verified_actual_citations=actual_citations,
            compiler_structural_errors=structural_recheck(answer, catalog, ARM),
            input_proof_is_not_model_usage=True, citation_attribution=prior.ATTRIBUTION,
            calculation_review={axis: axes.get(axis, 'UNRESOLVED') for axis in prior.CALC_AXES},
            source_requirement_policy=deepcopy(policy))
        rows.append(row)
    return rows


def summarize(rows):
    overall = prior._metrics(rows, ARM)
    joint = sum(r['verdict'] == 'CORRECT' and r['input_support'] == 'COMPLETE'
                and r['required_source_satisfaction'] in {'COMPLETE', 'NOT_APPLICABLE'}
                and r['citation_support'] == 'COMPLETE' and not r['compiler_structural_errors']
                and (r['actual_answer'].get('citation_validation') or {}).get('valid') is True for r in rows)
    overall['correct_joint_content_input_required_source_citation_and_structure'] = joint
    return {'qa_count': len(rows), 'annotation_count': len(rows), 'arms': [ARM], 'overall': [overall],
        'per_document': [prior._metrics([r for r in rows if r['dataset'] == ds], ARM, dataset=ds) for ds in DATASETS],
        'per_category': [prior._metrics([r for r in rows if r['category'] == c], ARM, category=c) for c in sorted({r['category'] for r in rows})],
        'authority': REVIEW_AUTHORITY, 'human_review_accepted': False, 'HPG_Gold_human_review_pending': True,
        'service_promotion_approved': False,
        'quality_gate': 'PENDING_REVIEW' if any(r['verdict'] in {'UNRESOLVED_REVIEW', 'REVIEW_REQUIRED'} or any(
            r[k] == 'UNRESOLVED' for k in ('input_support', 'citation_support', 'required_source_satisfaction')) for r in rows)
            else 'MEASURED_AI_ASSISTED_NOT_HUMAN_ACCEPTED',
        'no_numeric_match_as_semantic_verdict': True}


def render_html(packets, rows, summary):
    by = {(r['dataset'], r['qa_id']): r for r in rows or []}
    parts = ['<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
        '<title>M2/B · 150 đáp án và nguồn</title><style>body{font:15px system-ui;color:#183047;margin:24px}table{border-collapse:collapse;width:100%}td,th{border:1px solid #b9c9d8;padding:12px;vertical-align:top;width:50%}pre{white-space:pre-wrap;overflow-wrap:anywhere}th{background:#eaf1f7}details{margin:12px 0}</style>',
        '<h1>M2/B · 150 đáp án thực tế và nguồn</h1><p>Chỉ đánh giá sau khóa; có Gold. AI hỗ trợ, chưa human nghiệm thu. Không dùng packet này làm inference input.</p>',
        '<p>Quote/locator do ứng dụng lấy từ ID model chọn. Citation đúng cấu trúc không tự chứng minh đúng nội dung/kỳ/phạm vi.</p>']
    if summary:
        parts.append('<details><summary>Độ đo</summary><pre>' + escape(json.dumps(summary, ensure_ascii=False, indent=2)) + '</pre></details>')
    parts.append('<table><thead><tr><th>Câu hỏi và nguồn tham chiếu</th><th>Đáp án source-ID thực tế</th></tr></thead><tbody>')
    for p in packets:
        a = p['answers'][ARM]
        review = by.get((p['dataset'], p['qa_id']))
        source = {k: p[k] for k in ('gold_record', 'canonical_gold_sources', 'gold_table_source_context',
                  'source_requirement_policy', 'hits', 'source_catalog', 'evidence_payload') if k in p}
        parts.extend(['<tr><td><b>' + escape(p['dataset'] + ' / ' + p['qa_id']) + '</b><pre>' + escape(p['question']) + '</pre>',
            '<details><summary>Gold và nguồn để kiểm, không thuộc model input</summary><pre>' + escape(json.dumps(source, ensure_ascii=False, indent=2)) + '</pre></details></td>',
            '<td><pre>' + escape(a.get('answer_text', '')) + '</pre><b>' + escape(review['verdict'] if review else 'PENDING_REVIEW') + '</b>',
            '<details><summary>Actual output, citation và review</summary><pre>' + escape(json.dumps({'actual_answer': a, 'annotation': review}, ensure_ascii=False, indent=2)) + '</pre></details></td></tr>'])
    return ''.join(parts) + '</tbody></table></html>'


def compile_review(suite, review, annotations, output):
    suite, review, annotations = map(lambda x: Path(x).resolve(), (suite, review, annotations))
    out = boundary(output, suite, review)
    reader = prior.Reader()
    # Recheck original150 gate before decoding any review packet/Gold-bearing refs.
    prediction_lock, _, _, _, _ = suite_gate(reader, suite)
    lock = reader.read(review / 'packet_lock.json', 'POST_GENERATION_GATE_REVIEW_PACKET_LOCK')
    require(lock.get('PACKETS_LOCKED') is True and lock.get('qa_count') == 150 and lock.get('terminal_count') == 150
            and lock.get('generation_prediction_lock_sha256') == prior.sha_bytes((suite / 'prediction_lock.json').read_bytes()), 'review packet/generation anchor mismatch')
    require(lock.get('evaluation_tool_sha256') == prior.sha_bytes(Path(__file__).read_bytes())
            and lock.get('legacy_source_review_helper_sha256') == prior.sha_bytes((OWN / 'scripts/review_source_id_decimal_v1.py').read_bytes()), 'review compiler code drift')
    prior._verify_pins(reader, review, lock['artifact_pins'], required=('packets.jsonl', 'source_index.jsonl'))
    packets = reader.read(review / 'packets.jsonl', 'POST_ALL150_LOCK_REVIEW_PACKETS', True)
    sources = reader.read(review / 'source_index.jsonl', 'POST_ALL150_LOCK_REVIEW_SOURCE_INDEX', True)
    values = reader.read(annotations, 'POST_ALL150_LOCK_REVIEWER_ANNOTATIONS', True)
    registries = {ds: {} for ds in DATASETS}
    for s in sources:
        require(s['source_unit_id'] not in registries[s['dataset']], 'duplicate source registry identity')
        registries[s['dataset']][s['source_unit_id']] = s
    rows = validate_annotations(packets, values, registries)
    summary = summarize(rows)
    out.mkdir()
    write(out / 'annotations.jsonl', rows, True)
    write(out / 'summary.json', summary)
    write(out / 'query_answer_verdict.html', render_html(packets, rows, summary), text=True)
    write(out / 'access_log.json', {'reads': reader.reads, 'model_API_calls': 0,
          'Gold_used_for_inference': False, 'FPT_opened': False})
    write(out / 'review_lock.json', {'REVIEW_COMPILED': True, 'qa_count': 150, 'annotation_count': 150,
          'created_at': now(), 'generation_prediction_lock_sha256': prior.sha_bytes((suite / 'prediction_lock.json').read_bytes()),
          'packet_lock_sha256': prior.sha_bytes((review / 'packet_lock.json').read_bytes()),
          'annotations_input_sha256': prior.sha_bytes(annotations.read_bytes()),
          'artifact_pins': prior._pins(out), 'human_review_accepted': False, 'production_promoted': False})
    return {'status': 'M2_B150_REVIEW_COMPILED_AI_ASSISTED_NOT_HUMAN_ACCEPTED',
            'qa_count': 150, 'quality_gate': summary['quality_gate'], 'content_correct': summary['overall'][0]['content_correct']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', required=True)
    parser.add_argument('--output', required=True)
    stage = parser.add_mutually_exclusive_group(required=True)
    stage.add_argument('--prepare', action='store_true')
    stage.add_argument('--compile', action='store_true')
    parser.add_argument('--review')
    parser.add_argument('--annotations')
    args = parser.parse_args()
    if args.prepare:
        result = prepare(args.suite, args.output)
    else:
        require(args.review and args.annotations, '--compile needs --review and --annotations')
        result = compile_review(args.suite, args.review, args.annotations, args.output)
    print(json.dumps(result, ensure_ascii=True))
