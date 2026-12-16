"""Account for an interrupted, non-selected attempt without querying a model."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from run_statement_context_eval_v2 import RUN_ROOT, PREREG, load_cases, read, exclusive, file_hash


def main():
    attempt = RUN_ROOT / 'live_attempt_001'
    if (attempt / 'predictions_lock.json').exists():
        raise ValueError('completed attempt must not be reclassified')
    previous = attempt / 'paired_outcomes.jsonl'
    preserved = {r['case_id']: r for line in previous.read_text(encoding='utf8').splitlines()
                 for r in (json.loads(line),)}
    records = []
    for cohort, items in load_cases().items():
        for case in items:
            identity = case['case_id']
            records.append(preserved.get(identity, {'case_id': identity, 'cohort': cohort,
                'arms': {arm: {'status': 'NOT_SCHEDULED_OR_ROUTE_NOT_CAPTURED_AFTER_RUNTIME_EXIT'}
                         for arm in ('v10_control', 'statement_candidate')}}))
    snapshot = {p.relative_to(attempt).as_posix(): file_hash(p) for p in attempt.rglob('*') if p.is_file()}
    requests = []
    for folder in (attempt / 'provider/records').iterdir():
        terminal = folder / 'terminal.json'
        starts = list(folder.glob('attempt_*_started.json'))
        requests.append({'record_id': folder.name, 'durable_attempt_count': len(starts),
                         'terminal_present': terminal.exists(),
                         'terminal_sha256': file_hash(terminal) if terminal.exists() else None,
                         'http_status': read(terminal).get('http_status') if terminal.exists() else None})
    target = attempt / 'interrupted_all_slots.jsonl'
    with target.open('x', encoding='utf8') as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')
    lock = {'status': 'INTERRUPTED_RUNTIME_ATTEMPT_NOT_SELECTED_FOR_QUALITY',
            'sealed_at': datetime.now(timezone.utc).isoformat(), 'preregistration_sha256': file_hash(PREREG),
            'preserved_complete_case_rows': len(preserved), 'scheduled_case_count': len(records),
            'complete_original_outcomes_sha256': file_hash(previous), 'all_slots_sha256': file_hash(target),
            'original_artifact_pins': snapshot, 'provider_requests': requests,
            'reason': 'Original exec handle missing; WSL boot and process inspection prove original evaluation process absent. No duplicate provider request issued.',
            'discarded_or_replaced_outputs': False, 'quality_verdicts_before_restart': False,
            'Gold_reads': 0, 'FPT_reads': 0}
    exclusive(attempt / 'interruption_lock.json', lock)
    print(json.dumps({k: v for k, v in lock.items() if k not in ('original_artifact_pins', 'provider_requests')}))


if __name__ == '__main__':
    main()
