"""Strict registered review-chain gate around unchanged M2 v1 criteria.

Both complete generation gates must pass before any Gold-bearing review read.
No generation, API, candidate mixing, annotation repair or human acceptance.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts'), str(ROOT / 'src')]
RUNS = ROOT / 'runs'
AUDIT = RUNS / 'm1_m2_20261031_a/m2_generation_audit'
EVAL_REGISTRATION = AUDIT / 'b_evaluation_code_registration.json'
EVAL_REGISTRATION_SHA = '72c5a4b1ca214a76e8fda86cc66b79dc8afc61d44e55b6d8099459f6976f9bd1'
A_PREDICTION_SHA = '678056fb91def64790a53d15bc0e61ebd66f30ee7678d807145ca686055f4d20'
A_REVIEW_SHA = '49fa061e755f0817f82d1aba4e96a0193ef2feea92acc83747daf4c216d26753'
A_PACKET_SHA = 'f99e9ad6e7efed77c04f66e15508e14c5e55ad94910f1c680beeb50e70f5e7dd'
A_ANNOTATION_SHA = '38c9f8dc7a343a2ffd8a81b3d3b0621fb85098be4810366fb49136558b0ec809'
B_GENERATION_REGISTRATION_SHA = '25ec4da0923d712eaeaf76ee9efe9c4c43b2aaaf70e52342de00f05990d440f3'
B_INPUT_SHA = '62f46221dfa42f27ea397466633a580254699fb632ebeaa53a624b3b8f325654'
CRITERIA_SHA = 'd752b4b08a259daed75bbd0927f3ace923fa6a28a0197028aaeb4bf76dba6682'
CALC_AXES = {'route', 'operation', 'operands', 'rounding', 'unit', 'period', 'scope', 'required_source'}
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
SPECS = {
    'A': {'arm': 'source_id', 'suite': RUNS / 'm2_source_id_20261031_a',
          'packets': RUNS / 'm2_source_id_review_20261101_a',
          'compiled': RUNS / 'm2_source_id_review_compiled_20261101_a',
          'annotations': RUNS / 'm2_source_id_annotations_20261101_a'},
    'B': {'arm': 'source_decimal', 'suite': RUNS / 'm2_source_decimal_20261101_a',
          'packets': RUNS / 'm2_source_decimal_review_20261101_a',
          'compiled': RUNS / 'm2_source_decimal_review_compiled_20261101_a',
          'annotations': RUNS / 'm2_source_decimal_annotations_20261101_a'},
}

def require(ok, message):
    if not ok:
        raise ValueError('M2_CLOSEOUT_V2: ' + message)

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def strict_json(text):
    def pairs(values):
        result = {}
        for key, value in values:
            require(key not in result, 'duplicate JSON key')
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=pairs,
                      parse_constant=lambda value: require(False, 'nonfinite JSON'))

def metadata(path):
    return strict_json(Path(path).read_text(encoding='utf-8-sig'))

def verify_artifacts(folder, pins, required):
    """A self-declared empty/partial pin set is never a complete review lock."""
    folder = Path(folder).resolve()
    require(isinstance(pins, dict) and bool(pins) and set(required).issubset(pins), 'required artifact pins missing')
    for relative, digest in pins.items():
        require(isinstance(relative, str) and isinstance(digest, str) and re.fullmatch('[a-f0-9]{64}', digest), 'invalid artifact pin')
        path = (folder / relative).resolve()
        require(not Path(relative).is_absolute() and path != folder and path.is_relative_to(folder), 'artifact path escape')
        require(not path.is_symlink() and path.is_file() and sha(path) == digest, 'artifact hash drift')

def registered_modules():
    require(sha(EVAL_REGISTRATION) == EVAL_REGISTRATION_SHA, 'external pre-API evaluation registration drift')
    registration = metadata(EVAL_REGISTRATION)
    require(registration.get('status') == 'B_EVALUATION_RUBRIC_REGISTERED_BEFORE_ANY_POST'
            and registration.get('B_HTTP_calls') == 0 and registration.get('B_outputs_seen') is False,
            'pre-B evaluation anchor required')
    pins = registration.get('pins')
    required = ['prepare_m2_source_id_review_v1.py', 'prepare_m2_source_decimal_review_v1.py',
                'review_source_id_decimal_v1.py', 'compile_citation_answer_review_v1.py']
    require(isinstance(pins, dict) and all(str(ROOT / 'scripts' / p) in pins for p in required), 'evaluation code pins incomplete')
    for name, digest in pins.items():
        path = Path(name).resolve()
        require(path.is_relative_to(ROOT) and '.env' != path.name and 'fpt' not in str(path).casefold(), 'forbidden evaluation code pin')
        require(sha(path) == digest, 'registered evaluation code drift')
    require(sha(ROOT / 'scripts/close_m2_candidate_comparison_v1.py') == CRITERIA_SHA, 'registered v1 criteria drift')
    criteria = importlib.import_module('close_m2_candidate_comparison_v1')
    adapters = {key: importlib.import_module('prepare_m2_source_' +
                ('id' if key == 'A' else 'decimal') + '_review_v1') for key in SPECS}
    return registration, criteria, adapters

def anchor_generations(registration):
    """Metadata/hashes only; no B outcomes, Gold or review packets decoded."""
    a, b = SPECS['A']['suite'], SPECS['B']['suite']
    require(sha(a / 'prediction_lock.json') == A_PREDICTION_SHA, 'known A prediction lock drift')
    require(sha(b / 'registration_lock.json') == B_GENERATION_REGISTRATION_SHA, 'registered B generation anchor drift')
    require(registration['source_generation_registration_sha256'] == B_GENERATION_REGISTRATION_SHA
            and registration['candidate_A_prediction_lock_sha256'] == A_PREDICTION_SHA
            and registration['candidate_A_review_lock_sha256'] == A_REVIEW_SHA, 'external A/B generation linkage drift')
    require(sha(RUNS / 'm2_source_decimal_inputs_20261101_a/prepared_lock.json') == B_INPUT_SHA, 'registered B input lock drift')
    # This existence/metadata check is before any review/Gold read. The strict
    # adapter below verifies every runtime/source/terminal/checkpoint pin.
    lock = metadata(b / 'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('qa_count') == lock.get('arm_records') == 150
            and lock.get('all150_before_Gold_evaluation') is True
            and lock.get('registration_lock_sha256') == B_GENERATION_REGISTRATION_SHA
            and lock.get('source_prepared_lock_sha256') == B_INPUT_SHA, 'registered all150 B generation required')

def calc_completion(rows):
    calc = [r for r in rows if r['is_calculation']]
    require(len(calc) == 26, 'exact frozen Gold calculation subset26 required')
    for row in calc:
        axes = row.get('calculation_review')
        require(isinstance(axes, dict) and set(axes) == CALC_AXES, 'all eight calculation axes must be explicit')
        # Wrong/partial/refused outputs may legitimately remain unresolved.
        # Never manufacture an operation/period judgement to close a failed run.
        if row['verdict'] == 'CORRECT':
            require(all(value != 'UNRESOLVED' for value in axes.values()), 'correct calculation has unresolved review axes')
    return {axis: dict(Counter(r['calculation_review'][axis] for r in calc)) for axis in sorted(CALC_AXES)}

def resolved_review_completion(rows):
    """Preserve v1 completion semantics; templates are not finished reviews."""
    require(len(rows) == 150, 'complete150 semantic reviews required')
    for row in rows:
        require(row['verdict'] in ('CORRECT', 'PARTIAL', 'INCORRECT', 'ABSTAIN', 'OPERATIONAL_ERROR', 'REVIEW_REQUIRED'),
                'unfinished semantic review')
        require(all(row[key] != 'UNRESOLVED' for key in
                    ('input_support', 'citation_support', 'required_source_satisfaction')), 'unfinished source review')

def verified_evaluation_rows(adapters, reader, specs=SPECS):
    """Stage barrier: both actual generation verifiers precede Gold review I/O."""
    contexts = {key: adapters[key].suite_gate(reader, spec['suite']) for key, spec in specs.items()}
    return {key: load_review_chain(key, adapters[key], reader, spec, contexts[key]) for key, spec in specs.items()}

def load_review_chain(key, adapter, reader, spec, context):
    prediction, input_pr, data, outcomes, verified = context
    suite, packet_dir, compiled, annotations = (spec[n].resolve() for n in ('suite', 'packets', 'compiled', 'annotations'))
    prediction_sha = sha(suite / 'prediction_lock.json')
    if key == 'A':
        require(sha(compiled / 'review_lock.json') == A_REVIEW_SHA
                and sha(packet_dir / 'packet_lock.json') == A_PACKET_SHA
                and sha(annotations / 'annotation_lock.json') == A_ANNOTATION_SHA, 'known A review chain drift')
    compiled_lock = reader.read(compiled / 'review_lock.json', 'POST_BOTH_ALL150_GATES_COMPILED_REVIEW_LOCK')
    packet_lock = reader.read(packet_dir / 'packet_lock.json', 'POST_BOTH_ALL150_GATES_PACKET_LOCK')
    annotation_lock = reader.read(annotations / 'annotation_lock.json', 'POST_BOTH_ALL150_GATES_EXTERNAL_ANNOTATION_LOCK')
    require(compiled_lock.get('REVIEW_COMPILED') is True and compiled_lock.get('qa_count') == compiled_lock.get('annotation_count') == 150
            and compiled_lock.get('human_review_accepted') is False and compiled_lock.get('production_promoted') is False, 'complete provisional review lock required')
    require(packet_lock.get('PACKETS_LOCKED') is True and packet_lock.get('qa_count') == packet_lock.get('terminal_count') == 150
            and packet_lock.get('prepared_arms') == [spec['arm']] and packet_lock.get('generation_joint_lock_verified') is True
            and Path(packet_lock.get('generation_suite', '')).resolve() == suite, 'packet/generation identity drift')
    packet_sha = sha(packet_dir / 'packet_lock.json')
    require(compiled_lock.get('generation_prediction_lock_sha256') == packet_lock.get('generation_prediction_lock_sha256')
            == annotation_lock.get('prediction_lock_sha256') == prediction_sha
            and compiled_lock.get('packet_lock_sha256') == annotation_lock.get('packet_lock_sha256') == packet_sha,
            'prediction/packet/annotation chain drift')
    require(packet_lock.get('evaluation_tool_sha256') == sha(adapter.__file__)
            and packet_lock.get('legacy_source_review_helper_sha256') == sha(ROOT / 'scripts/review_source_id_decimal_v1.py'), 'pinned evaluator/helper code drift')
    require(annotation_lock.get('qa_count') == 150 and annotation_lock.get('authority') == 'AI_ASSISTED_PROVISIONAL'
            and annotation_lock.get('human_review_accepted') is False, 'external annotation lock must remain provisional')
    verify_artifacts(compiled, compiled_lock.get('artifact_pins'),
                     ('annotations.jsonl', 'summary.json', 'query_answer_verdict.html', 'access_log.json'))
    verify_artifacts(packet_dir, packet_lock.get('artifact_pins'),
                     ('packets.jsonl', 'source_index.jsonl', 'source_policy.json', 'generation_verification.json'))
    verify_artifacts(annotations, annotation_lock.get('reviewer_ledger_pins'), ())
    require(compiled_lock.get('annotations_input_sha256') == annotation_lock.get('annotations_sha256')
            == sha(annotations / 'annotations150.jsonl'), 'external annotation bytes differ')
    packets = reader.read(packet_dir / 'packets.jsonl', 'POST_BOTH_ALL150_GATES_REVIEW_PACKETS', True)
    source_index = reader.read(packet_dir / 'source_index.jsonl', 'POST_BOTH_ALL150_GATES_CANONICAL_INDEX', True)
    values = reader.read(annotations / 'annotations150.jsonl', 'POST_BOTH_ALL150_GATES_LOCKED_REVIEWER_VALUES', True)
    compiled_rows = reader.read(compiled / 'annotations.jsonl', 'POST_BOTH_ALL150_GATES_COMPILED_ROWS', True)
    require(len(packets) == len(values) == len(compiled_rows) == 150, 'complete150 review matrix required')
    policy = adapter.prior._policy(reader)
    require(reader.read(packet_dir / 'source_policy.json', 'POST_BOTH_ALL150_GATES_HUMAN_SOURCE_POLICY') == policy, 'human source policy drift')
    # Rebuild canonical Gold/source packets from the exact gated scientific
    # inputs rather than trusting a self-consistent forged packet/catalog.
    from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports
    frozen, frozen_pins = verify_frozen_package(ROOT.parent)
    require(frozen_pins == input_pr['frozen_package_pins'], 'frozen source evaluator drift')
    by_outcome = {(r['dataset'], r['qa_id']): r for r in outcomes}
    registries, expected_index, expected_order = {}, [], []
    for ds in DATASETS:
        cfg = input_pr['dataset_configs'][ds]
        source_rows = reader.read(adapter.local(cfg['registry_path']), 'POST_BOTH_ALL150_GATES_ACTUAL_CANONICAL_REGISTRY', True)
        registry = {r['source_unit_id']: r for r in source_rows}
        require(len(registry) == len(source_rows), 'duplicate canonical source ID')
        registries[ds] = registry
        expected_index.extend({'dataset': ds, **r} for r in source_rows)
        raw_gold = reader.raw(adapter.local(cfg['gold_path']), 'POST_BOTH_ALL150_GATES_HASHED_GOLD_ONLY_FOR_RECONSTRUCTION')
        require(hashlib.sha256(raw_gold).hexdigest() == cfg['gold_sha256'], 'frozen Gold hash drift')
        gold = [strict_json(line) for line in raw_gold.decode('utf-8-sig').splitlines() if line.strip()]
        reader.reads[-1]['decoded'] = True
        with _frozen_imports(frozen, frozen_pins):
            resolve = importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
            ids = resolve(adapter.adapt_gold_schema(gold), source_rows)
        questions = data['datasets'][ds]['questions']
        require([(g['id'], g['question']) for g in gold] == [(q['qa_id'], q['question']) for q in questions], 'Gold/question order drift')
        for g, q in zip(gold, questions):
            case = data['datasets'][ds]['cases'][q['qa_id']]
            packet = adapter.packet(ds, q, g, case, by_outcome[ds, q['qa_id']], ids[q['qa_id']], registry, policy)
            expected_order.append((ds, q['qa_id']))
            require(packets[len(expected_order)-1] == packet, 'review packet differs from actual source/catalog/Gold/outcome')
    require(source_index == expected_index, 'review registry differs from actual canonical registry')
    rows = adapter.validate_annotations(packets, values, registries)
    require(rows == compiled_rows, 'compiled rows differ from revalidated actual-source annotations')
    require(reader.read(compiled / 'summary.json', 'POST_BOTH_ALL150_GATES_COMPILED_METRICS') == adapter.summarize(rows), 'compiled metrics differ from unchanged rubric')
    resolved_review_completion(rows)
    axis_counts = calc_completion(rows)
    return {'rows': rows, 'calculation_axis_counts': axis_counts,
            'prediction_lock_sha256': prediction_sha, 'packet_lock_sha256': packet_sha,
            'review_lock_sha256': sha(compiled / 'review_lock.json'),
            'annotation_lock_sha256': sha(annotations / 'annotation_lock.json')}

def close(output):
    output = Path(output).resolve()
    require(output.parent == RUNS and re.fullmatch(r'm1_m2_closeout_[0-9]{8}_[a-z0-9]+', output.name)
            and not output.exists() and not output.is_symlink(), 'append-only dedicated closeout boundary')
    registration, criteria, adapters = registered_modules()
    anchor_generations(registration)
    reader = adapters['A'].prior.Reader()
    verified = verified_evaluation_rows(adapters, reader)
    result = criteria.compare(verified['A']['rows'], verified['B']['rows'])
    result.update(created_at=datetime.now(timezone.utc).isoformat(), status='M1_M2_TECHNICAL_CYCLE_CLOSED',
        maximum_two_candidates_used=True, human_review_accepted=False, authority='AI_ASSISTED_PROVISIONAL',
        HPG_Gold_human_review_pending=True, FPT_opened=False, M3_M4_M5_executed=False,
        production_promoted=False, quality_thresholds_human_approved=False,
        gate_version='close_m2_candidate_comparison_v2', criteria_v1_unchanged=True,
        A_review_lock_sha256=verified['A']['review_lock_sha256'], B_review_lock_sha256=verified['B']['review_lock_sha256'],
        A_prediction_lock_sha256=verified['A']['prediction_lock_sha256'], B_prediction_lock_sha256=verified['B']['prediction_lock_sha256'])
    proof = {'status': 'REGISTERED_GENERATION_AND_ACTUAL_SOURCE_REVIEW_CHAINS_VERIFIED',
        'A': {k: v for k, v in verified['A'].items() if k != 'rows'},
        'B': {k: v for k, v in verified['B'].items() if k != 'rows'},
        'reads': reader.reads, 'semantic_authority': 'AI_ASSISTED_PROVISIONAL',
        'A_missing_finally_log_records_remains_42': True,
        'source_body_verification_is_not_OS_or_wire_audit': True,
        'human_review_accepted': False, 'API_calls': 0, 'FPT_opened': False}
    output.mkdir()
    for name, data in [('comparison.json', result), ('chain_verification.json', proof)]:
        with (output / name).open('x', encoding='utf8', newline='\n') as stream:
            stream.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    lock = {'M1_M2_TECHNICAL_CLOSEOUT_LOCKED': True, 'qa_count_per_candidate': 150,
        'human_review_accepted': False, 'production_promoted': False,
        'criteria_v1_sha256': CRITERIA_SHA, 'gate_v2_sha256': sha(__file__),
        'artifact_pins': {name: sha(output / name) for name in ('comparison.json', 'chain_verification.json')}}
    with (output / 'closeout_lock.json').open('x', encoding='utf8', newline='\n') as stream:
        stream.write(json.dumps(lock, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: result[k] for k in ('status', 'selected_reference_candidate', 'technical_quality_conclusion')}))
    return result

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    close(parser.parse_args().output)
