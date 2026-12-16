"""New post-composite review adapter; never claims the parent runtime passed.

Historical Gold is opened only after verify_composite proves all300. The 187
parent rows, existing orphan Timeout closure and112 live rows retain origins.
No old gate is patched, no output parser/arithmetic/model is run by this module.
"""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import argparse
import json
import math
from pathlib import Path
import re
import sys

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(OWN / 'scripts'))
import review_source_id_decimal_v1 as LEGACY

VERSION = 'NEW_COMPOSITE_POSTLOCK_REVIEW_ADAPTER_V1'
CLASSIFICATION = 'OPS_ONLY_PREREGISTERED_CONTINUATION_NOT_ORIGINAL_RUNTIME_PASS'
OLD_PACKET_LOCK_SHA256 = LEGACY.OLD_PACKET_LOCK_SHA256
CODE_FILES = {'tool': Path(__file__).resolve(),
    'composite_verifier': OWN / 'scripts/verify_source_contract_composite_v1.py',
    'annotation_helpers': OWN / 'scripts/review_source_id_decimal_v1.py',
    'reference_helpers': OWN / 'scripts/compile_citation_answer_review_v1.py'}
OPS_MODULES = ('run_source_contract_continuation_v1.py', 'verify_source_contract_composite_v1.py',
               'review_source_contract_composite_v1.py', 'build_source_contract_composite_workbench_v1.py')
DELIVERY_TEXT = ('Composite: giữ nguyên 187 outputs cha; 1 orphan closure từ Timeout đã POST, không POST lại; '
    '112 outputs live mới. Đây không phải 300 outputs mới. Parent vẫn INCOMPLETE; không đạt runtime cũ. '
    'Outer deadline = registration + 7200 giây; transport segment tối đa 5400 giây; global calls tối đa 601. '
    'AI hỗ trợ, human acceptance còn chờ; không promote service hoặc mở FPT.')


def require(ok, message):
    if not ok: raise ValueError('SOURCE_COMPOSITE_DELIVERY: ' + message)


def _sha(path): return sha256(Path(path).read_bytes()).hexdigest()


def _code_pins():
    return {name: {'path': str(Path(path).resolve()), 'sha256': _sha(path)} for name, path in CODE_FILES.items()}


def _check_code(pins):
    require(isinstance(pins, dict) and set(pins) == set(CODE_FILES), 'delivery code pins missing')
    for name, path in CODE_FILES.items():
        require(pins[name] == {'path': str(Path(path).resolve()), 'sha256': _sha(path)}, 'delivery code pin drift: ' + name)


def verify_composite(suite):
    # This is the NEW legitimate gate. Never call or monkeypatch the old gate.
    from verify_source_contract_composite_v1 import verify_composite as verifier
    return verifier(suite)


def check_ops_code(verified):
    """Bind delivery to the four operator code hashes registered BEFORE API."""
    pins = verified.get('ops_code_pins')
    require(isinstance(pins, dict), 'pre-API operator code pins missing from verified composite')
    for name in OPS_MODULES:
        target = Path(__file__).resolve().with_name(name)
        require(any(LEGACY.local(path) == target and digest == _sha(target) for path, digest in pins.items()),
            'pre-API operator code pin missing/drift: ' + name)


def delivery_metadata(value):
    require(isinstance(value, dict), 'composite verifier result required')
    rows, lock, ledger, v = (value.get(k) for k in ('rows', 'lock', 'origin_ledger', 'verification'))
    require(isinstance(rows, list) and len(rows) == 300 and isinstance(lock, dict)
        and lock.get('PREDICTIONS_LOCKED') is True and lock.get('all300_before_new_Gold_evaluation') is True
        and lock.get('qa_count') == 150 and lock.get('arm_records') == 300 and lock.get('Gold_content_reads') == 0
        and lock.get('classification') == CLASSIFICATION and lock.get('original_runtime_pass') is False,
        'verified complete300 composite lock required')
    require(isinstance(value.get('lock_sha256'), str) and re.fullmatch(r'[0-9a-f]{64}', value['lock_sha256']), 'composite lock SHA256')
    expected = [f'a_source_id_{i:04d}' for i in range(1, 151)] + [f'b_source_decimal_{i:04d}' for i in range(1, 151)]
    require([r.get('record_id') for r in rows] == expected and isinstance(ledger, dict) and set(ledger) == set(expected), 'composite ordered matrix/origin ledger')
    segments = ['parent'] * 187 + ['orphan_closure'] + ['continuation'] * 112
    require(all(isinstance(ledger[k], dict) and ledger[k].get('segment') == segment
        and isinstance(ledger[k].get('source_path'), str) and ledger[k]['source_path'] for k, segment in zip(expected, segments)),
        'exact187 parent +1 b38 orphan closure +112 continuation origins required')
    require(isinstance(v, dict) and all(v.get(k) == count for k, count in
        [('parent_records', 187), ('orphan_records', 1), ('continuation_records', 112), ('parent_original_wall_seconds', 5400),
         ('parent_calls', 242), ('global_max_calls', 601)]) and v.get('original_runtime_pass') is False
        and isinstance(v.get('parent_status'), str) and v['parent_status'].startswith('INCOMPLETE'), 'composite runtime/origin proof metadata')
    times = ('parent_created_epoch', 'parent_original_deadline_epoch', 'registration_epoch', 'outer_deadline_epoch',
             'continuation_created_epoch', 'continuation_deadline_epoch')
    require(all(type(v.get(k)) in (int, float) and math.isfinite(v[k]) for k in times), 'runtime epochs must be known')
    require(v['parent_original_deadline_epoch'] == v['parent_created_epoch'] + 5400
        and v['outer_deadline_epoch'] == v['registration_epoch'] + 7200
        and v['registration_epoch'] <= v['continuation_created_epoch'] < v['continuation_deadline_epoch']
        <= min(v['outer_deadline_epoch'], v['continuation_created_epoch'] + 5400)
        and type(v.get('global_calls')) is int and 242 <= v['global_calls'] <= 601, 'runtime/call bounds drift')
    return {'classification': CLASSIFICATION, 'retained_parent_records': 187, 'orphan_closure_records': 1,
        'new_live_records': 112, 'logical_outcome_count': 300, 'durable_provider_terminal_count': 299,
        'ops_timeout_closure_count': 1, 'terminal_count_semantics': 'LOGICAL_OUTCOMES_INCLUDING_ONE_OPS_CLOSURE',
        'fresh300': False, 'parent_status': v['parent_status'], 'original_runtime_pass': False,
        'outer_window_from_registration_seconds': 7200, 'segment_transport_cap_seconds': 5400, 'global_call_cap': 601,
        'label': DELIVERY_TEXT, 'verification': deepcopy(v)}


def _new_output(output, prefix):
    output = Path(output).resolve()
    require(not output.exists() and output.parent == OWN / 'runs' and output.name.startswith(prefix), 'append-only output boundary')
    return output


def _historical(reader, old_packet):
    blob = reader.raw(old_packet / 'packet_lock.json', 'POST_COMPOSITE300_HISTORICAL_PACKET_LOCK')
    require(sha256(blob).hexdigest() == OLD_PACKET_LOCK_SHA256, 'fixed historical packet lock drift')
    reader.reads[-1]['decoded'] = True; lock = LEGACY.strict_json(blob.decode('utf-8-sig'))
    require(lock.get('PACKETS_LOCKED') is True and lock.get('qa_count') == 150 and lock.get('terminal_count') == 300
        and lock.get('generation_joint_lock_verified') is True
        and all(lock.get('integrity', {}).get(k) is True for k in LEGACY.INTEGRITY_KEYS), 'historical packet integrity required')
    LEGACY._verify_pins(reader, old_packet, lock.get('artifact_pins'), required=('packets.jsonl', 'source_index.jsonl'))
    return (reader.read(old_packet / 'packets.jsonl', 'POST_COMPOSITE300_HISTORICAL_EVALUATION_ONLY', True),
            reader.raw(old_packet / 'source_index.jsonl', 'POST_COMPOSITE300_CANONICAL_SOURCE_BYTE_COPY'))


def _source_policy(reader):
    # The pinned explicit source requirement receipt is evaluation-only authority.
    return LEGACY._policy(reader)


def prepare_review(suite, old_packet, output):
    suite, old_packet = Path(suite).resolve(), Path(old_packet).resolve()
    output = _new_output(output, 'source_contract_composite_review_')
    code = _code_pins(); verified = verify_composite(suite); check_ops_code(verified)
    delivery = delivery_metadata(verified); _check_code(code)
    reader = LEGACY.Reader(); originals, source_bytes = _historical(reader, old_packet); policy = _source_policy(reader)
    data, outcomes = verified['prepared'], verified['rows']
    questions = [(ds, q) for ds in LEGACY.DATASETS for q in data['datasets'][ds]['questions']]
    require(len(originals) == len(questions) == 150 and [(p.get('dataset'), p.get('qa_id'), p.get('question')) for p in originals]
        == [(ds, q['qa_id'], q['question']) for ds, q in questions], 'historical/composite question order drift')
    answers = {(r['dataset'], r['qa_id'], r['arm']): r for r in outcomes}; packets = []
    for original, (ds, q) in zip(originals, questions):
        case = data['datasets'][ds]['cases'][q['qa_id']]
        require(original.get('source_catalog') == case['prepared']['source_catalog']
            and original.get('evidence_payload') == case['prepared']['evidence_payload'], 'historical/composite actual input drift')
        if 'hits' in original: require(original['hits'] == case['hits'], 'historical/composite Top5 drift')
        packet = deepcopy({key: item for key, item in original.items() if key != 'answers'})
        exact = {arm: deepcopy(answers[ds, q['qa_id'], arm]) for arm in LEGACY.ARMS}
        packet.update(answers=exact, answer_origin_by_arm={arm: deepcopy(verified['origin_ledger'][row['record_id']]) for arm, row in exact.items()},
            source_requirement_policy=deepcopy(policy), evaluation_only=True, review_authority='AI_ASSISTED_PROVISIONAL_NOT_HUMAN_ACCEPTANCE',
            citation_attribution=LEGACY.ATTRIBUTION, backend_source_context_states=deepcopy(case['prepared'].get('source_context_states', {})),
            backend_context_is_not_user_prompt=True, composite_delivery=deepcopy(delivery))
        packets.append(packet)
    require(sum(bool(p['gold_record'].get('calculation')) for p in packets) == 26, 'frozen postlock calculation subset must contain26')
    _check_code(code); check_ops_code(verified); output.mkdir()
    LEGACY._write(output / 'packets.jsonl', packets, lines=True); LEGACY._write(output / 'source_index.jsonl', source_bytes, raw=True)
    LEGACY._write(output / 'source_policy.json', policy); LEGACY._write(output / 'runtime_execution_history.json', delivery)
    LEGACY._write(output / 'origin_ledger.json', verified['origin_ledger'])
    LEGACY._write(output / 'access_log.json', {'composite_gate_reads': verified.get('read_log', []), 'postgate_reads': reader.reads,
        'stage': 'POST_STRICT_COMPOSITE300_GATE_EVALUATION_ONLY', 'new_api_calls': 0, 'Gold_used_for_inference': False, 'FPT_opened': False})
    LEGACY._write(output / 'packet_lock.json', {'COMPOSITE_PACKETS_LOCKED': True, 'schema_version': VERSION,
        'classification': CLASSIFICATION, 'qa_count': 150, 'terminal_count': 300, 'composite_generation_verified': True,
        'logical_outcome_count': 300, 'durable_provider_terminal_count': 299, 'ops_timeout_closure_count': 1,
        'terminal_count_semantics': 'LOGICAL_OUTCOMES_INCLUDING_ONE_OPS_CLOSURE',
        'source_composite_suite': str(suite), 'source_composite_lock_sha256': verified['lock_sha256'],
        'source_old_packet_lock_sha256': OLD_PACKET_LOCK_SHA256, 'code_pins': code, 'pre_API_ops_code_pins': verified['ops_code_pins'],
        'integrity': {k: True for k in LEGACY.INTEGRITY_KEYS}, 'delivery': delivery, 'original_runtime_pass': False,
        'human_review_accepted': False, 'created_at': datetime.now(timezone.utc).isoformat(), 'artifact_pins': LEGACY._pins(output)})
    return {'status': 'COMPOSITE300_REVIEW_PACKETS_READY_AI_ASSISTED_HUMAN_PENDING', 'qa_count': 150, 'terminal_count': 300,
        'logical_outcome_count': 300, 'durable_provider_terminal_count': 299, 'ops_timeout_closure_count': 1,
        'terminal_count_semantics': 'LOGICAL_OUTCOMES_INCLUDING_ONE_OPS_CLOSURE', 'packet_lock_sha256': _sha(output / 'packet_lock.json'), 'delivery': delivery}


def compile_review(review, annotations, output, *, suite=None):
    review, annotations = Path(review).resolve(), Path(annotations).resolve()
    output = _new_output(output, 'source_contract_composite_report_'); reader = LEGACY.Reader()
    lock = reader.read(review / 'packet_lock.json', 'COMPOSITE_PACKET_LOCK_METADATA_GATE_ONLY')
    require(lock.get('COMPOSITE_PACKETS_LOCKED') is True and lock.get('schema_version') == VERSION
        and lock.get('qa_count') == 150 and lock.get('terminal_count') == 300 and lock.get('composite_generation_verified') is True
        and lock.get('classification') == CLASSIFICATION and lock.get('original_runtime_pass') is False
        and lock.get('source_old_packet_lock_sha256') == OLD_PACKET_LOCK_SHA256, 'complete new composite packet lock required')
    _check_code(lock.get('code_pins'))
    source = Path(lock.get('source_composite_suite', '')).resolve()
    if suite is not None: require(Path(suite).resolve() == source, 'composite source path differs')
    verified = verify_composite(source); check_ops_code(verified); delivery = delivery_metadata(verified)
    require(verified['lock_sha256'] == lock.get('source_composite_lock_sha256') and delivery == lock.get('delivery'), 'packet/composite anchor or delivery drift')
    require(lock.get('pre_API_ops_code_pins') == verified['ops_code_pins'], 'packet/pre-API operator code pins drift')
    _check_code(lock['code_pins'])
    LEGACY._verify_pins(reader, review, lock.get('artifact_pins'), required=('packets.jsonl', 'source_index.jsonl', 'origin_ledger.json', 'source_policy.json'))
    require(reader.read(review / 'origin_ledger.json', 'POST_COMPOSITE_GATE_ORIGIN_PARITY') == verified['origin_ledger'], 'packet/composite origins drift')
    policy = _source_policy(reader)
    require(reader.read(review / 'source_policy.json', 'POST_COMPOSITE_GATE_LITERAL_SOURCE_POLICY') == policy, 'source policy receipt drift')
    packets = reader.read(review / 'packets.jsonl', 'POST_COMPOSITE_GATE_PACKET_GOLD_AND_ACTUAL_ANSWERS', True)
    sources = reader.read(review / 'source_index.jsonl', 'POST_COMPOSITE_GATE_CANONICAL_SOURCES', True)
    exact = {(r['dataset'], r['qa_id'], r['arm']): r for r in verified['rows']}
    require(len(packets) == 150 and all(p.get('answers') == {arm: exact.get((p.get('dataset'), p.get('qa_id'), arm)) for arm in LEGACY.ARMS}
        for p in packets), 'packet answers differ from exact composite outcomes')
    require(all(p.get('source_requirement_policy') == policy for p in packets), 'packet literal required-source policy drift')
    registries = {ds: {} for ds in LEGACY.DATASETS}
    for row in sources:
        require(row.get('dataset') in registries and isinstance(row.get('source_unit_id'), str)
            and row['source_unit_id'] not in registries[row['dataset']], 'canonical source matrix/duplicate drift')
        registries[row['dataset']][row['source_unit_id']] = row
    files = sorted(annotations.glob('*.jsonl')) if annotations.is_dir() else [annotations]
    require(bool(files), 'annotation files missing')
    manual = [r for path in files for r in reader.read(path, 'POST_COMPOSITE300_SUPPLIED_AI_PROVISIONAL_ANNOTATIONS', True)]
    # Only these pure helpers classify/aggregate supplied review annotations.
    rows = LEGACY.validate_annotations(packets, manual, registries); summary = LEGACY.summarize(rows)
    summary.update(status='COMPOSITE300_AI_ASSISTED_REVIEW_COMPLETE_HUMAN_PENDING', classification=CLASSIFICATION,
        logical_outcome_count=300, durable_provider_terminal_count=299, ops_timeout_closure_count=1,
        terminal_count_semantics='LOGICAL_OUTCOMES_INCLUDING_ONE_OPS_CLOSURE',
        delivery=delivery, original_runtime_pass=False, new_api_calls=0, comparison_gate=LEGACY.comparison_gate(summary, lock['integrity']),
        materialization_does_not_establish_semantics=True, FPT_opened=False,
        limitations=[DELIVERY_TEXT, 'DEV đã biết Gold; không phải held-out hoặc same-time controlled fresh300.',
                     'Verdict do reviewer cung cấp; không tự chứng minh semantic correctness từ citation hoặc arithmetic.',
                     'Human acceptance vẫn pending; không promote service, freeze ứng viên hoặc mở FPT.'])
    html = LEGACY.render_html(packets, rows, summary).replace('<h1>', '<p>' + DELIVERY_TEXT + '</p><h1>', 1)
    _check_code(lock['code_pins']); check_ops_code(verified); output.mkdir()
    LEGACY._write(output / 'annotations.jsonl', rows, lines=True); LEGACY._write(output / 'summary.json', summary)
    LEGACY._write(output / 'query_answer_verdict.html', html, text=True)
    LEGACY._write(output / 'access_log.json', {'composite_gate_reads': verified.get('read_log', []), 'postgate_reads': reader.reads,
        'stage': 'POST_STRICT_COMPOSITE300_AND_PACKET_PIN_GATE', 'new_api_calls': 0, 'old_Gold_predictions_mutated': False})
    LEGACY._write(output / 'review_lock.json', {'schema_version': VERSION, 'classification': CLASSIFICATION,
        'source_composite_lock_sha256': verified['lock_sha256'], 'source_packet_lock_sha256': _sha(review / 'packet_lock.json'),
        'annotation_count': 300, 'qa_count': 150, 'code_pins': lock['code_pins'], 'pre_API_ops_code_pins': verified['ops_code_pins'], 'original_runtime_pass': False,
        'logical_outcome_count': 300, 'durable_provider_terminal_count': 299, 'ops_timeout_closure_count': 1,
        'terminal_count_semantics': 'LOGICAL_OUTCOMES_INCLUDING_ONE_OPS_CLOSURE',
        'authority': 'AI_ASSISTED_PROVISIONAL', 'human_verdict': None, 'human_review_accepted': False, 'artifact_pins': LEGACY._pins(output)})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__); sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('prepare'); p.add_argument('--suite', required=True); p.add_argument('--old-packet', required=True); p.add_argument('--output', required=True)
    p = sub.add_parser('compile'); p.add_argument('--review', required=True); p.add_argument('--annotations', required=True); p.add_argument('--output', required=True); p.add_argument('--suite')
    a = parser.parse_args()
    result = prepare_review(a.suite, a.old_packet, a.output) if a.command == 'prepare' else compile_review(a.review, a.annotations, a.output, suite=a.suite)
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__': main()
