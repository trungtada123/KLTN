"""Reconcile source-label witness counts; not financial evidence recall."""
import json
from pathlib import Path

from evaluate_ai_query_interpreter_v1 import witness_coverage

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_interpreter_20261102_a'


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def main():
    cases = {case['id']: case for case in rows(RUN / 'cases.jsonl')}
    mapping = json.loads((RUN / 'source_witness_to_chunk.json').read_text(encoding='utf8'))
    result = {'method': 'EACH_AUTHOR_ID_HAS_ANY_MAPPED_CHUNK_IN_TOP5',
        'targets': 'reference and resolved: after_reply IDs for ambiguous; initial: original IDs',
        'metric_is_gold_recall': False, 'groups': {}, 'records': []}
    for row in rows(RUN / 'retrieval_outcomes.jsonl'):
        case = cases[row['case_id']]
        resolved = row['stage'] == 'resolved' or (row['arm'] == 'reference' and case['expected_action'] == 'CLARIFY')
        coverage = witness_coverage(case, row, mapping, resolved=resolved)
        result['records'].append({'case_id': case['id'], 'arm': row['arm'], 'stage': row['stage'],
            'unsafe_initial_ambiguous': case['expected_action'] == 'CLARIFY' and row['stage'] == 'initial',
            'coverage': coverage})
    for arm in ('rules', 'ai', 'reference'):
        group = [r for r in result['records'] if r['arm'] == arm]
        hits = [r['case_id'] for r in group if r['coverage']['all_author_witnesses_contained']]
        result['groups'][arm] = {'observed_retrievals': len(group), 'witness_complete': len(hits), 'case_ids': hits,
            'explicit_quantitative_queries': sum(row['retrieval_trace']['query_features']['explicit_quantitative']
                for row in rows(RUN / 'retrieval_outcomes.jsonl') if row['arm'] == arm)}
    with (RUN / 'retrieval_metric_reconciliation.json').open('x', encoding='utf8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps(result['groups'], ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
