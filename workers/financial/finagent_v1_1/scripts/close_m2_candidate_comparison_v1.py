"""Apply pre-B comparison criteria to two fully locked/reviewed150 matrices.

No generation, candidate mixing, numeric-match grading or human acceptance.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')

def require(ok, message):
    if not ok:
        raise ValueError('M2_CLOSEOUT: ' + message)

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def joint(row):
    return (row['verdict'] == 'CORRECT' and row['input_support'] == 'COMPLETE'
            and row['required_source_satisfaction'] in ('COMPLETE', 'NOT_APPLICABLE')
            and row['citation_support'] == 'COMPLETE' and not row['compiler_structural_errors']
            and (row['actual_answer'].get('citation_validation') or {}).get('valid') is True)

def metric(rows):
    correct = sum(r['verdict'] == 'CORRECT' for r in rows)
    answered = sum(r['verdict'] in ('CORRECT', 'PARTIAL', 'INCORRECT') for r in rows)
    structural = sum(not r['compiler_structural_errors'] and
        (r['actual_answer'].get('citation_validation') or {}).get('valid') is True for r in rows)
    calc = [r for r in rows if r['is_calculation']]
    return {'qa_count': len(rows), 'content_correct': correct, 'joint_correct': sum(map(joint, rows)),
            'answered': answered, 'content_selective_accuracy': correct / answered if answered else None,
            'joint_selective_accuracy': sum(map(joint, rows)) / answered if answered else None,
            'verdict_counts': dict(Counter(r['verdict'] for r in rows)),
            'answered_with_complete_citation_support': sum(r['citation_support'] == 'COMPLETE' and
                r['verdict'] in ('CORRECT', 'PARTIAL', 'INCORRECT') for r in rows),
            'structural_valid': structural, 'calculation_count': len(calc),
            'calculation_content_correct': sum(r['verdict'] == 'CORRECT' for r in calc),
            'calculation_joint_correct': sum(map(joint, calc))}

def load_review(folder, arm):
    folder = Path(folder).resolve()
    require(folder.parent == ROOT / 'runs' and folder.name.startswith('m2_source_'), 'dedicated reviewed input')
    lock = json.loads((folder / 'review_lock.json').read_text(encoding='utf8'))
    require(lock.get('REVIEW_COMPILED') is True and lock['qa_count'] == lock['annotation_count'] == 150,
            'complete150 compiled review required')
    for name, digest in lock['artifact_pins'].items():
        path = (folder / name).resolve()
        require(path.is_relative_to(folder) and sha(path) == digest, 'compiled review pin drift')
    rows = [json.loads(s) for s in (folder / 'annotations.jsonl').open(encoding='utf8')]
    require(len(rows) == len({(r['dataset'], r['qa_id']) for r in rows}) == 150, 'unique150 matrix required')
    require([r['dataset'] for r in rows] == [ds for ds in DATASETS for _ in range(50)], 'canonical dataset order')
    for r in rows:
        require(r['arm'] == arm and r['authority'] == 'AI_ASSISTED_PROVISIONAL' and r['human_verdict'] is None,
                'arm or human authority mismatch')
        require(r['verdict'] in ('CORRECT', 'PARTIAL', 'INCORRECT', 'ABSTAIN', 'OPERATIONAL_ERROR', 'REVIEW_REQUIRED'),
                'unfinished semantic review')
        require(all(r[k] != 'UNRESOLVED' for k in ('input_support', 'citation_support', 'required_source_satisfaction')),
                'unfinished source review')
    return folder, lock, rows

def compare(a_rows, b_rows):
    require(len(a_rows) == len(b_rows) == 150, 'both150 outcomes required')
    changes = []
    for a, b in zip(a_rows, b_rows):
        require((a['dataset'], a['qa_id']) == (b['dataset'], b['qa_id']), 'question identity/order mismatch')
        for key in ('question', 'context_sha256'):
            require(a['actual_answer'][key] == b['actual_answer'][key], 'scientific question/context changed')
        require(a['is_calculation'] == b['is_calculation'] and a['category'] == b['category'], 'evaluation target changed')
        changes.append({'dataset': a['dataset'], 'qa_id': a['qa_id'], 'A_verdict': a['verdict'], 'B_verdict': b['verdict'],
            'A_joint': joint(a), 'B_joint': joint(b), 'A_errors': a['error_types'], 'B_errors': b['error_types']})
    per_doc = {ds: {'A': metric([r for r in a_rows if r['dataset'] == ds]),
                    'B': metric([r for r in b_rows if r['dataset'] == ds])} for ds in DATASETS}
    a, b = metric(a_rows), metric(b_rows)
    require(a['content_correct'] == 132 and a['joint_correct'] == 126 and a['answered'] == 141
            and a['structural_valid'] == 149 and a['calculation_joint_correct'] == 18,
            'registered A reference metrics differ; cannot silently change comparison basis')
    checks = {'joint_overall_improves': b['joint_correct'] > a['joint_correct'],
        'joint_each_document_not_worse': all(v['B']['joint_correct'] >= v['A']['joint_correct'] for v in per_doc.values()),
        'content_each_document_not_worse': all(v['B']['content_correct'] >= v['A']['content_correct'] for v in per_doc.values()),
        'incorrect_each_document_not_more': all(v['B']['verdict_counts'].get('INCORRECT', 0) <=
            v['A']['verdict_counts'].get('INCORRECT', 0) for v in per_doc.values()),
        'calculation_joint_each_document_not_worse': all(v['B']['calculation_joint_correct'] >=
            v['A']['calculation_joint_correct'] for v in per_doc.values()),
        'answered_coverage_not_worse': b['answered'] >= a['answered'],
        'structural_valid_not_worse': b['structural_valid'] >= a['structural_valid']}
    selected = 'B' if all(checks.values()) else 'A'
    chosen = b if selected == 'B' else a
    proposed_absolute = {'joint_overall_at_least_85_percent': chosen['joint_correct'] / 150 >= .85,
        'joint_each_document_at_least_80_percent': all(v[selected]['joint_correct'] / 50 >= .8 for v in per_doc.values()),
        'joint_selective_at_least_95_percent': chosen['joint_selective_accuracy'] is not None and chosen['joint_selective_accuracy'] >= .95,
        'answered_coverage_at_least_85_percent': chosen['answered'] / 150 >= .85,
        'calculation_joint_at_least_90_percent': chosen['calculation_joint_correct'] / chosen['calculation_count'] >= .9,
        'citation_structure_100_percent': chosen['structural_valid'] == 150,
        'citation_semantic_support_at_least_95_percent': chosen['answered'] > 0 and
            chosen['answered_with_complete_citation_support'] / chosen['answered'] >= .95}
    return {'A': a, 'B': b, 'per_document': per_doc, 'relative_B_checks': checks,
            'selected_reference_candidate': selected, 'no_per_question_candidate_mixing': True,
            'absolute_proposed_checks_not_human_approved': proposed_absolute,
            'technical_quality_conclusion': 'RESEARCH_TARGETS_MET_HUMAN_PENDING' if all(proposed_absolute.values()) else 'NO_GO_M2_QUALITY',
            'changes': changes}

def close(a, b, output):
    output = Path(output).resolve()
    require(output.parent == ROOT / 'runs' and output.name.startswith('m1_m2_closeout_') and not output.exists(), 'append-only closeout boundary')
    ap, al, ar = load_review(a, 'source_id')
    bp, bl, br = load_review(b, 'source_decimal')
    result = compare(ar, br)
    result.update(created_at=datetime.now(timezone.utc).isoformat(), status='M1_M2_TECHNICAL_CYCLE_CLOSED',
        maximum_two_candidates_used=True, human_review_accepted=False, authority='AI_ASSISTED_PROVISIONAL',
        HPG_Gold_human_review_pending=True, FPT_opened=False, M3_M4_M5_executed=False,
        production_promoted=False, quality_thresholds_human_approved=False,
        A_review_lock_sha256=sha(ap / 'review_lock.json'), B_review_lock_sha256=sha(bp / 'review_lock.json'),
        A_prediction_lock_sha256=al['generation_prediction_lock_sha256'],
        B_prediction_lock_sha256=bl['generation_prediction_lock_sha256'])
    output.mkdir()
    (output / 'comparison.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps({k: result[k] for k in ('status', 'selected_reference_candidate', 'technical_quality_conclusion')}))
    return result

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--a', required=True)
    parser.add_argument('--b', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    close(args.a, args.b, args.output)
