"""Merge independent post-lock document reviews, never infer any verdict."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts'), str(ROOT / 'src')]
import prepare_m2_source_decimal_review_v1 as adapter

OUT = ROOT / 'runs/m2_source_decimal_annotations_20261101_a'
REVIEW = ROOT / 'runs/m2_source_decimal_review_20261101_a'
SUITE = ROOT / 'runs/m2_source_decimal_20261101_a'

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def require_complete_annotations(rows):
    # A resolved review of a backend NEEDS_REVIEW outcome is a real terminal
    # failure, not an unfinished evaluator annotation. Keep it in denominator.
    assert len(rows) == 150 and all(r['verdict'] != 'UNRESOLVED_REVIEW' for r in rows), 'complete verdict review required'
    assert all(all(r[k] != 'UNRESOLVED' for k in ('input_support', 'citation_support', 'required_source_satisfaction'))
               for r in rows), 'complete source review required'

def main():
    assert not (OUT / 'annotation_lock.json').exists(), 'append-only annotation lock'
    assert not (OUT / 'annotations150.jsonl').exists(), 'preserve merged annotations'
    reader = adapter.prior.Reader()
    # Full source/runtime/generation proof precedes all Gold-bearing packet I/O.
    generation_lock, _, data, outcomes, verified = adapter.suite_gate(reader, SUITE)
    del data, outcomes, verified
    lock = reader.read(REVIEW / 'packet_lock.json', 'POST_B150_PACKET_LOCK')
    assert lock['PACKETS_LOCKED'] and lock['qa_count'] == lock['terminal_count'] == 150
    assert lock['generation_prediction_lock_sha256'] == sha(SUITE / 'prediction_lock.json')
    assert lock['evaluation_tool_sha256'] == sha(adapter.__file__)
    adapter.prior._verify_pins(reader, REVIEW, lock['artifact_pins'], required=('packets.jsonl', 'source_index.jsonl'))
    packets = reader.read(REVIEW / 'packets.jsonl', 'POST_B150_REVIEW_PACKETS', True)
    sources = reader.read(REVIEW / 'source_index.jsonl', 'POST_B150_SOURCE_REGISTRY', True)
    registries = {ds: {} for ds in adapter.DATASETS}
    for source in sources:
        assert source['source_unit_id'] not in registries[source['dataset']]
        registries[source['dataset']][source['source_unit_id']] = source
    names = ['sawaco/annotations50.jsonl', 'acb/annotations50.jsonl', 'hpg/annotations50.jsonl']
    merged, pins = [], {}
    for name, ds in zip(names, adapter.DATASETS):
        path = OUT / name
        records = reader.read(path, 'POST_B150_MANUAL_DOCUMENT_ANNOTATIONS', True)
        assert len(records) == 50 and all(r['dataset'] == ds for r in records)
        merged.extend(records)
        pins[name] = sha(path)
    assert len(merged) == len({(a['dataset'], a['qa_id']) for a in merged}) == 150
    indexed = {(a['dataset'], a['qa_id']): a for a in merged}
    merged = [indexed[p['dataset'], p['qa_id']] for p in packets]
    rows = adapter.validate_annotations(packets, merged, registries)
    summary = adapter.summarize(rows)
    require_complete_annotations(rows)
    target = OUT / 'annotations150.jsonl'
    target.write_text(''.join(json.dumps(a, ensure_ascii=False) + '\n' for a in merged), encoding='utf8')
    record = {'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'AI_ASSISTED_B150_REVIEW_LOCKED_NOT_HUMAN_ACCEPTANCE',
        'qa_count': 150, 'authority': 'AI_ASSISTED_PROVISIONAL', 'human_review_accepted': False,
        'prediction_lock_sha256': sha(SUITE / 'prediction_lock.json'),
        'packet_lock_sha256': sha(REVIEW / 'packet_lock.json'),
        'annotations_sha256': sha(target), 'reviewer_ledger_pins': pins,
        'API_calls': 0, 'FPT_opened': False}
    (OUT / 'annotation_lock.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    (OUT / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    (OUT / 'merge_access_log.json').write_text(json.dumps({'reads': reader.reads,
        'Gold_in_inference': False, 'all150_lock_gate_verified': True, 'API_calls': 0}, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps({'status': record['status'], 'qa_count': 150,
        'content_correct': summary['overall'][0]['content_correct'],
        'joint_correct': summary['overall'][0]['correct_joint_content_input_required_source_citation_and_structure']}))

if __name__ == '__main__':
    main()
